"""Confirmation workflow for skills that need the speaker's approval."""
import json
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from brain.actions import PendingAction
from brain.permission import SKILL_REQUIRES_CONFIRMATION, check_permission
from tests.fakes import FakeClient, call, offline_planner, online_planner


@pytest.fixture
def path():
    fd, p = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.remove(p)
    yield p
    if os.path.exists(p):
        os.remove(p)


def sam_with_project(planner):
    planner.set_user("Sam")
    planner.current_user.remember_fact("project", "rover")
    return planner


def request_forget(path):
    """Sam asks Aegis to forget a fact; the model calls forget_fact."""
    client = FakeClient([call("forget_fact", key="project")],
                        "Should I forget your project? (yes/no)")
    planner = sam_with_project(online_planner(path, client))
    reply = planner.respond("please forget my project")
    return planner, client, reply


def events(log, prefix="action."):
    return [e["event"] for e in log.tail(200) if e["event"].startswith(prefix)]


# ------------------------------------------------------------ policy

def test_permission_reports_confirmation_until_confirmed():
    assert "forget_fact" in SKILL_REQUIRES_CONFIRMATION
    first = check_permission("forget_fact", "claimed")
    assert first.allowed and first.requires_confirmation
    assert not check_permission("forget_fact", "claimed", confirmed=True).requires_confirmation
    assert not check_permission("forget_fact", "guest").allowed
    # Unknown skills are simply denied; confirming wouldn't help.
    assert not check_permission("unlock_door", "verified").requires_confirmation


# ------------------------------------------------------------ request

def test_model_call_creates_pending_action_and_runs_nothing(path, isolated_audit_log):
    planner, client, reply = request_forget(path)
    assert reply == "Should I forget your project? (yes/no)"
    assert planner.current_user.facts["project"] == "rover"  # not deleted yet
    action = planner.pending_action
    assert (action.skill, action.arguments) == ("forget_fact", {"key": "project"})
    result = json.loads(client.function_results()[0]["result"][0]["text"])
    assert result["status"] == "awaiting_confirmation"
    assert events(isolated_audit_log) == ["action.confirmation_requested"]


def test_yes_executes_and_model_reports(path, isolated_audit_log):
    planner, client, _ = request_forget(path)
    client.responses.append("Done, I've forgotten your project.")
    reply = planner.respond("yes")
    assert "project" not in planner.current_user.facts
    assert planner.pending_action is None
    assert reply == "Done, I've forgotten your project."
    assert "[ACTION]" in client.calls[-1]["system_instruction"]
    assert '"ok": true' in client.calls[-1]["system_instruction"]
    assert events(isolated_audit_log)[-1] == "action.executed"


def test_hindi_yes_executes(path):
    planner, client, _ = request_forget(path)
    planner.respond("हाँ")
    assert "project" not in planner.current_user.facts


def test_no_cancels(path, isolated_audit_log):
    planner, client, _ = request_forget(path)
    planner.respond("no, keep it")
    assert planner.current_user.facts["project"] == "rover"
    assert planner.pending_action is None
    assert "did NOT" in client.calls[-1]["system_instruction"]
    assert events(isolated_audit_log)[-1] == "action.cancelled"


def test_unrelated_reply_supersedes_and_later_yes_does_nothing(path):
    planner, client, _ = request_forget(path)
    planner.respond("actually, what's the weather?")
    assert planner.pending_action is None
    planner.respond("yes")
    assert planner.current_user.facts["project"] == "rover"


def test_expired_confirmation_does_not_run(path):
    planner, client, _ = request_forget(path)
    planner.pending_action.created_at -= 3600
    planner.respond("yes")
    assert planner.current_user.facts["project"] == "rover"
    assert "expired" in client.calls[-1]["system_instruction"]


def test_speaker_change_drops_pending_action(path):
    planner, client, _ = request_forget(path)
    planner.set_user("Alex")
    assert planner.pending_action is None
    planner.set_user("Sam")
    planner.respond("yes")
    assert planner.current_user.facts["project"] == "rover"


def test_reset_drops_pending_action(path):
    planner, client, _ = request_forget(path)
    planner.reset_conversation()
    assert planner.pending_action is None


def test_permission_rechecked_at_execution(path, monkeypatch):
    from brain import permission
    from brain.identity import AuthStatus

    planner, client, _ = request_forget(path)
    monkeypatch.setitem(permission.SKILL_MIN_STATUS, "forget_fact", AuthStatus.VERIFIED)
    planner.respond("yes")
    assert planner.current_user.facts["project"] == "rover"
    assert "not permitted" in client.calls[-1]["system_instruction"]


def test_only_one_pending_action_per_turn(path):
    client = FakeClient([call("forget_fact", "c1", key="project"),
                         call("forget_fact", "c2", key="hobby")], "ok")
    planner = sam_with_project(online_planner(path, client))
    planner.respond("forget my project and my hobby")
    results = [json.loads(r["result"][0]["text"]) for r in client.function_results(1)]
    assert results[0]["status"] == "awaiting_confirmation"
    assert "already awaiting" in results[1]["error"]
    assert planner.pending_action.arguments == {"key": "project"}


def test_action_refused_while_name_confirmation_pending(path):
    client = FakeClient([call("forget_fact", key="project")], "ok")
    planner = online_planner(path, client)
    planner.respond("my name is Sam")  # guest: forget_fact needs CLAIMED anyway
    assert planner.pending_action is None
    planner.pending_name = "Sam"
    assert "confirm the user's name first" in planner._request_confirmation(
        "forget_fact", {"key": "project"})["error"]


def test_offline_confirmation_uses_scripted_outcome(path):
    planner = sam_with_project(offline_planner(path))
    planner.pending_action = PendingAction("forget_fact", {"key": "project"},
                                           planner.current_user.user_id, 'forget your "project"')
    reply = planner.respond("yes")
    assert reply == 'Done: forget your "project".'
    assert "project" not in planner.current_user.facts


def test_offline_failed_action_reports_error(path):
    planner = sam_with_project(offline_planner(path))
    planner.pending_action = PendingAction("forget_fact", {"key": "hobby"},
                                           planner.current_user.user_id, 'forget your "hobby"')
    reply = planner.respond("हाँ")
    assert "hobby" in reply and "no saved fact" in reply


def test_bridge_exposes_pending_action(path):
    from aegis_bridge import AegisBridge

    planner, _, _ = request_forget(path)
    pending = AegisBridge(planner).state()["pending_action"]
    assert pending["skill"] == "forget_fact"
    assert pending["description"] == 'forget your "project"'
    assert 0 < pending["expires_in_s"] <= 120


# ------------------------------------------------------------ voice

def test_tts_selects_voice_for_language():
    from voice.tts import select_voice

    engine = Mock()
    engine.getProperty.return_value = [
        SimpleNamespace(id="zira", name="Microsoft Zira Desktop - English (United States)", languages=[]),
        SimpleNamespace(id="kalpana", name="Microsoft Kalpana Desktop - Hindi", languages=[]),
    ]
    assert select_voice(engine, "hi")
    engine.setProperty.assert_called_with("voice", "kalpana")
    assert select_voice(engine, "en")
    engine.setProperty.assert_called_with("voice", "zira")


def test_tts_skips_speech_without_voice_for_language():
    import voice.tts as tts

    engine = Mock()
    engine.getProperty.return_value = [SimpleNamespace(id="zira", name="English", languages=[])]
    fake = Mock()
    fake.init.return_value = engine
    original, status = tts.pyttsx3, tts.tts_status()
    tts.pyttsx3 = fake
    try:
        tts.speak("नमस्ते", language="hi")
        engine.say.assert_not_called()
        assert tts.tts_status()["status"] == "NO_VOICE"
    finally:
        tts.pyttsx3 = original
        tts._record(status["status"], status["detail"])


def test_stt_locale(monkeypatch):
    from voice.stt import stt_locale

    monkeypatch.delenv("AEGIS_STT_LANGUAGE", raising=False)
    assert stt_locale("hi") == "hi-IN"
    assert stt_locale(None) == "en-US"
    monkeypatch.setenv("AEGIS_STT_LANGUAGE", "hi-IN")
    assert stt_locale("en") == "hi-IN"
