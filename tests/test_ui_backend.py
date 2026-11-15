"""Backend contract for the Godot UI: face pose, measured health, model info
and voice feedback. Nothing here may be a hardcoded claim."""

import array
import os
from unittest.mock import patch

import pytest

from brain.emotion_context import AegisEmotion, ResponseEmotionContext
from brain.face import EXPRESSIONS, expression_for, face_state
from tests.fakes import FakeClient, offline_planner, online_planner


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "memory.json")


def _ctx(tendency, intensity, source="regulation"):
    return ResponseEmotionContext(label="neutral", trust="medium", aegis=AegisEmotion(
        tendency=tendency, intensity=intensity, valence=0.0, arousal=0.3,
        dominance=0.5, confidence=1.0, source=source))


def _bridge(planner):
    from aegis_bridge import AegisBridge

    bridge = AegisBridge(planner)
    bridge.mic_probe = lambda: "microphone ready: 1 device(s); default input will be used"
    return bridge


# ---------------------------------------------------------------- face

@pytest.mark.parametrize("tendency,expected", [
    ("happy", "HAPPY"), ("amused", "HAPPY"),
    ("concerned", "CONCERNED"),
    ("angry", "CONCERNED"),  # the face never escalates into anger
    ("calm", "NEUTRAL"), ("focused", "NEUTRAL"),
    ("confused", "CONFUSED"), ("surprised", "SURPRISED"),
    ("something-new", "NEUTRAL"), (None, "NEUTRAL"),
])
def test_tendency_maps_to_an_implemented_expression(tendency, expected):
    assert expression_for(tendency) == expected
    assert expected in EXPRESSIONS


def test_face_intensity_follows_engine_intensity():
    weak = face_state(_ctx("happy", 0.1))
    strong = face_state(_ctx("happy", 0.9))
    assert weak["expression"] == strong["expression"] == "HAPPY"
    assert 0.35 <= weak["intensity"] < strong["intensity"] <= 1.0
    assert strong["engine_intensity"] == 0.9 and strong["source"] == "emotion"


def test_face_is_neutral_without_emotional_evidence():
    face = face_state(ResponseEmotionContext.baseline())
    assert face == {"expression": "NEUTRAL", "intensity": 0.0, "tendency": "neutral",
                    "engine_intensity": 0.0, "source": "baseline"}


def test_face_shows_thinking_while_a_reply_is_generated():
    face = face_state(_ctx("happy", 0.8), status="thinking")
    assert face["expression"] == "THINKING" and face["source"] == "status"
    assert face_state(_ctx("happy", 0.8), status="speaking")["expression"] == "HAPPY"


def test_state_carries_face_from_the_live_emotion_context(path):
    planner = offline_planner(path)
    planner.respond("I'm really worried, everything is going wrong")
    state = _bridge(planner).state()
    assert state["face"]["expression"] == "CONCERNED"
    assert state["face"]["tendency"] == planner.emotion_context.aegis.tendency
    assert state["emotion_intensity"] == round(planner.emotion_context.aegis.intensity, 3)


# --------------------------------------------------------------- model

def test_model_comes_from_configuration(path):
    with patch.dict(os.environ, {"AEGIS_MODEL": "gemini-test-model"}):
        planner = offline_planner(path)
    info = planner.provider_info()
    assert info["model"] == "gemini-test-model"
    assert info["model_source"] == "env:AEGIS_MODEL"
    assert info["configured"] is False and info["active_backend"] == "offline"
    assert info["backends"] == ["scripted", "cloud", "offline"]


def test_model_call_uses_the_configured_model(path):
    with patch.dict(os.environ, {"AEGIS_MODEL": "gemini-test-model"}):
        client = FakeClient("hello from the model")
        planner = online_planner(path, client)
    planner.respond("tell me about the rover")
    assert client.calls and all(c["model"] == "gemini-test-model" for c in client.calls)
    assert planner.provider_info()["model_replies"] == 1


def test_default_model_is_reported_as_default(path):
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("AEGIS_MODEL", None)
        planner = offline_planner(path)
    assert planner.provider_info()["model_source"] == "default"


def test_settings_report_live_configuration_not_placeholders(path):
    settings = _bridge(offline_planner(path)).settings_state()
    for placeholder in ("theme", "poll_interval_s", "tts_enabled"):
        assert placeholder not in settings
    assert settings["model_configured"] is False
    assert settings["reply_backends"] == ["scripted", "cloud", "offline"]
    from voice.stt import LISTEN_TIMEOUT_SECONDS
    assert settings["stt_timeout_s"] == LISTEN_TIMEOUT_SECONDS


# -------------------------------------------------------------- health

def test_llm_health_is_untested_until_the_model_actually_replies(path):
    client = FakeClient("model reply")
    planner = online_planner(path, client)
    bridge = _bridge(planner)
    assert bridge.health()["llm"]["status"] == "CONFIGURED (untested)"
    planner.respond("hello")  # scripted greeting: the model is not called
    assert bridge.health()["llm"]["status"] == "CONFIGURED (untested)"
    planner.respond("tell me about the rover")
    assert bridge.health()["llm"]["status"] == "OK"


def test_llm_health_reports_unconfigured_and_errors(path):
    assert _bridge(offline_planner(path)).health()["llm"]["status"] == "NOT CONFIGURED"
    planner = online_planner(path, FakeClient(TimeoutError("slow")))
    planner.respond("tell me about the rover")
    llm = _bridge(planner).health()["llm"]
    assert llm["status"].startswith("ERROR") and "TimeoutError" in llm["detail"]


def test_mic_status_is_probed_in_the_background_and_cached(path):
    bridge = _bridge(offline_planner(path))
    calls = []
    bridge.mic_probe = lambda: calls.append(1) or "no microphones detected"
    first = bridge.health()["stt"]
    assert first["status"] in {"CHECKING", "UNAVAILABLE"}  # never blocks the poll
    stt = bridge._stt_health(fresh=True)
    assert stt == {"status": "UNAVAILABLE", "detail": "no microphones detected"}
    count = len(calls)
    bridge.health()
    bridge.health()
    assert len(calls) == count  # fresh result is reused, not re-probed per poll


def test_state_includes_health_and_model_summary(path):
    state = _bridge(offline_planner(path)).state()
    assert set(state["health"]) == {"bridge", "llm", "stt", "tts"}
    assert state["model"]["configured"] is False
    assert state["model"]["active_backend"] == "offline"


# --------------------------------------------------------------- voice

def test_listening_is_refused_while_aegis_speaks_or_answers(path):
    bridge = _bridge(offline_planner(path))
    bridge.status = "speaking"
    assert bridge.start_listening() == (False, "aegis is speaking")
    bridge.status = "thinking"
    assert bridge.start_listening() == (False, "aegis is still answering")


def test_listen_worker_reports_level_and_specific_errors(path):
    from voice.stt import ListenResult

    bridge = _bridge(offline_planner(path))

    def fake_listen(status_callback=None, language=None, level_callback=None):
        level_callback(0.2, False)
        level_callback(0.7, True)
        snapshot.update(bridge.listen_state())
        return ListenResult(error_kind="timeout", error="Didn't hear anything for 6s")

    snapshot = {}
    with patch("aegis_bridge.listen_detailed", fake_listen), \
            patch("aegis_bridge.threading.Thread") as thread:
        thread.side_effect = lambda target, daemon: type("T", (), {"start": staticmethod(target)})()
        assert bridge.start_listening() == (True, "")

    assert snapshot["input_level"] == 0.7 and snapshot["input_peak"] == 0.7
    assert snapshot["speech_detected"] is True
    assert snapshot["elapsed_s"] is not None and snapshot["timeout_s"] == 6
    final = bridge.listen_state()
    assert final["listen_status"] == "error" and final["error_kind"] == "timeout"
    assert final["input_level"] == 0.0 and bridge.status == "ready"


def test_rms_level_measures_pcm_loudness():
    from voice.stt import rms_level

    silence = array.array("h", [0] * 512).tobytes()
    quiet = array.array("h", [300, -300] * 256).tobytes()
    loud = array.array("h", [20000, -20000] * 256).tobytes()
    assert rms_level(silence) == (0.0, 0.0)
    assert 0.0 < rms_level(quiet)[1] < rms_level(loud)[1] <= 1.0
    assert rms_level(loud, sample_width=3) == (0.0, 0.0)  # unmeasured widths: silence


def test_metered_stream_passes_audio_through_and_reports_levels():
    from voice.stt import _MeteredStream

    chunk = array.array("h", [20000, -20000] * 8).tobytes()

    class Stream:
        closed = False

        def read(self, size):
            return chunk

    levels = []
    stream = _MeteredStream(Stream(), 2, lambda level, speech: levels.append((level, speech)),
                            lambda: 300)
    assert stream.read(16) == chunk
    assert stream.closed is False  # other attributes are delegated
    assert levels and levels[0][1] is True


def test_device_probe_never_races_a_capture():
    import voice.stt as stt

    if stt.sr is None:
        pytest.skip("speech_recognition not installed")
    with patch.object(stt.sr.Microphone, "list_microphone_names",
                      side_effect=AssertionError("PortAudio touched during capture")):
        with stt._PORTAUDIO_LOCK:  # what a capture holds
            assert stt.microphone_status() == stt.IN_USE_STATUS
