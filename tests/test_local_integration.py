"""Local SLMs end to end through Planner.respond(): routing, Hindi/Hinglish/
English, and that identity, trust, emotion, memory and confirmation keep
working with scripted -> local -> cloud -> offline. Only the llama.cpp
runtime is faked; config, selector, manager, prompts and planner are real."""
import os
import tempfile

import pytest

from tests.fakes import LARGE, SMALL, FakeClient, FakeModelRuntime, call, local_planner


@pytest.fixture
def path():
    fd, p = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.remove(p)
    yield p
    if os.path.exists(p):
        os.remove(p)


def system_prompt(runtime, index=-1):
    return runtime.calls[index][1][0]["content"]


# ------------------------------------------------------------ routing & languages

def test_english_chat_is_answered_by_small_local_model(path, tmp_path):
    runtime = FakeModelRuntime(replies={SMALL: "Sure, here's a quick one."})
    planner = local_planner(path, runtime, tmp_path)
    reply = planner.respond("tell me a joke")
    assert reply == "Sure, here's a quick one."
    assert planner.last_route["source"] == "local"
    assert planner.last_local["model"] == SMALL and planner.local_replies == 1
    assert planner.model_replies == 0
    system = system_prompt(runtime)
    assert "You are Aegis" in system and "Reply in English" in system
    assert "no tools" in system
    assert planner.current_user.turns[-1] == {"role": "assistant", "content": reply}


def test_devanagari_hindi_uses_large_model_and_devanagari_policy(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "मैं ठीक हूँ, आप बताइए।"})
    planner = local_planner(path, runtime, tmp_path)
    reply = planner.respond("आज तुम क्या कर रहे हो?")
    assert reply == "मैं ठीक हूँ, आप बताइए।"
    assert planner.last_local["model"] == LARGE
    assert (planner.last_language, planner.last_style) == ("hi", "devanagari")
    assert "Devanagari" in system_prompt(runtime) and "not Hinglish" in system_prompt(runtime)


def test_hinglish_in_hinglish_out_and_style_persists(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "Main badhiya hoon! Aap batao, kya plan hai?",
                                        SMALL: "Theek hai."})
    planner = local_planner(path, runtime, tmp_path)
    reply = planner.respond("aaj kya chal raha hai bhai")
    assert reply.startswith("Main badhiya")
    assert (planner.last_language, planner.last_style) == ("hi", "latin")
    assert "Hinglish" in system_prompt(runtime) and "Do not use Devanagari" in system_prompt(runtime)
    # A too-short follow-up keeps the conversation's Hinglish style.
    planner.respond("ok")
    assert (planner.last_language, planner.last_style) == ("hi", "latin")
    assert "Hinglish" in system_prompt(runtime)


def test_hinglish_local_prompt_has_example_turn_before_history(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "Haan yaar, sab theek hai.", SMALL: "Nice."})
    planner = local_planner(path, runtime, tmp_path)
    planner.respond("aaj kya chal raha hai bhai")
    messages = runtime.calls[-1][1]
    # system, example user/assistant, then the real conversation.
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    assert messages[1]["content"] == "kaise ho aap?"
    assert messages[-1]["content"] == "aaj kya chal raha hai bhai"
    # The example is prompt scaffolding only, never stored as conversation.
    assert all(t["content"] != "kaise ho aap?" for t in planner.current_user.turns)
    # English and Devanagari prompts carry no example turn.
    planner.respond("tell me a joke")
    assert [m["content"] for m in runtime.calls[-1][1]].count("kaise ho aap?") == 0


def test_devanagari_style_persists_through_short_latin_reply(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "ठीक है।"})
    planner = local_planner(path, runtime, tmp_path)
    planner.respond("आज मौसम अच्छा लग रहा है दोस्त")  # Hindi chat; "मौसम" is a tool word
    planner.respond("ok")
    assert (planner.last_language, planner.last_style) == ("hi", "devanagari")


def test_model_replying_in_wrong_script_falls_back(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "I'm doing well, thanks."})
    planner = local_planner(path, runtime, tmp_path)
    reply = planner.respond("आप कैसे हो दोस्त, सब ठीक?")
    assert planner.last_route["source"] == "offline"
    assert "not in hi" in planner.last_backend_errors["local"]
    assert "मॉडल" in reply  # Hindi offline notice, not the English model text


def test_romanized_hindi_offline_reply_is_romanized(path, tmp_path):
    # No usable local model and no cloud: scripted/offline answer in Hinglish.
    runtime = FakeModelRuntime(installed=False)
    planner = local_planner(path, runtime, tmp_path)
    greeting = planner.respond("namaste")
    assert greeting.startswith("Namaste!") and "naam" in greeting
    notice = planner.respond("mujhe ek kahani sunao yaar")
    assert planner.last_route["source"] == "offline"
    assert "GEMINI_API_KEY" in notice and "model" in notice.lower()
    assert not any("ऀ" <= ch <= "ॿ" for ch in greeting + notice)


def test_scripted_greeting_bypasses_local_model(path, tmp_path):
    runtime = FakeModelRuntime()
    planner = local_planner(path, runtime, tmp_path)
    assert "what should i call you" in planner.respond("hello").lower()
    assert planner.last_route["source"] == "scripted"
    assert runtime.generated_by() == []


def test_swap_avoidance_keeps_large_model_for_simple_followup(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "Gravity is a pull between masses.",
                                        SMALL: "Haha."})
    planner = local_planner(path, runtime, tmp_path)
    planner.respond("explain gravity to me")
    planner.respond("tell me a joke")
    assert runtime.generated_by() == [LARGE, LARGE]
    assert ("load", SMALL) not in runtime.log


# ------------------------------------------------------------ cognitive systems preserved

def test_identity_flow_stays_deterministic_with_local_model(path, tmp_path):
    runtime = FakeModelRuntime()
    planner = local_planner(path, runtime, tmp_path)
    ask = planner.respond("my name is Sam")
    assert "should i remember you as sam" in ask.lower()
    assert planner.pending_name == "Sam"
    done = planner.respond("yes")
    assert planner.current_user.display_name == "Sam" and "sam" in done.lower()
    assert runtime.generated_by() == []  # directives never reach the local model


def test_local_prompt_carries_memory_trust_emotion_and_history(path, tmp_path):
    runtime = FakeModelRuntime(replies={SMALL: "Nice.", LARGE: "Nice."})
    planner = local_planner(path, runtime, tmp_path)
    planner.set_user("Sam")
    planner.current_user.remember_fact("project", "six-wheel rover")
    planner.respond("i finished the chassis today")
    planner.respond("it took ages but it works")
    messages = runtime.calls[-1][1]
    system = messages[0]["content"]
    assert "project: six-wheel rover" in system           # memory
    assert "Current mood:" in system                      # emotion engine output
    assert planner.last_emotion_state is not None          # emotion engine ran
    assert [m["role"] for m in messages[1:]] == ["user", "assistant", "user"]  # history
    assert messages[-1]["content"] == "it took ages but it works"


def test_low_trust_guest_gets_careful_tone_and_name_question(path, tmp_path):
    runtime = FakeModelRuntime(replies={SMALL: "Okay!"})
    planner = local_planner(path, runtime, tmp_path)
    planner.respond("tell me a joke")
    system = system_prompt(runtime)
    assert planner.last_trust == "low"
    assert "formal and careful" in system
    assert "ask their name" in system


def test_tool_request_goes_to_cloud_and_confirmation_still_works(path, tmp_path):
    client = FakeClient([call("forget_fact", key="project")],
                        "Should I forget your project? (yes/no)", "Done, it's forgotten.")
    runtime = FakeModelRuntime()
    planner = local_planner(path, runtime, tmp_path, client=client)
    planner.set_user("Sam")
    planner.current_user.remember_fact("project", "rover")

    reply = planner.respond("please forget my project")
    assert reply == "Should I forget your project? (yes/no)"
    assert planner.last_route["source"] == "llm"
    assert planner.pending_action is not None and runtime.generated_by() == []

    planner.respond("yes")
    assert "project" not in planner.current_user.facts
    assert runtime.generated_by() == []  # confirmed-action outcome is a directive


def test_tool_request_without_cloud_is_answered_honestly_by_local(path, tmp_path):
    runtime = FakeModelRuntime(replies={LARGE: "I can't check the weather right now."})
    planner = local_planner(path, runtime, tmp_path)
    reply = planner.respond("what's the weather in Delhi")
    assert planner.last_route["source"] == "local" and "can't" in reply


# ------------------------------------------------------------ failure recovery

def test_local_failure_falls_back_to_cloud(path, tmp_path):
    runtime = FakeModelRuntime(replies={SMALL: RuntimeError("llama_decode returned -1"),
                                        LARGE: RuntimeError("llama_decode returned -1")})
    client = FakeClient("Cloud to the rescue.")
    planner = local_planner(path, runtime, tmp_path, client=client)
    assert planner.respond("tell me a joke") == "Cloud to the rescue."
    assert planner.last_route["source"] == "llm"
    assert "llama_decode" in planner.last_backend_errors["local"]
    # Local failed, cloud worked: the cloud row must not report ERROR.
    from aegis_bridge import AegisBridge
    bridge = AegisBridge(planner)
    assert not bridge.health()["llm"]["status"].startswith("ERROR")
    assert bridge.integrations_state()["local_llm"]["status"].startswith("ERROR")


def test_everything_down_answers_offline_in_users_language(path, tmp_path):
    runtime = FakeModelRuntime(load_errors={SMALL: OSError("bad gguf"), LARGE: OSError("bad gguf")})
    planner = local_planner(path, runtime, tmp_path, client=FakeClient(ConnectionError("down")))
    reply = planner.respond("आज तुम क्या सोच रहे हो दोस्त")
    assert planner.last_route["source"] == "offline"
    assert "मॉडल" in reply
    assert planner.current_user.turns[-1]["content"] == reply


def test_broken_model_is_benched_after_repeated_failures(path, tmp_path):
    runtime = FakeModelRuntime(load_errors={SMALL: OSError("bad gguf")}, replies={LARGE: "Hi!"})
    planner = local_planner(path, runtime, tmp_path)
    manager = planner.local_backend.manager
    planner.respond("tell me a joke")           # small fails to load, large answers
    assert planner.last_local["model"] == LARGE
    planner.respond("tell me another joke")     # large is resident: no retry of small
    assert runtime.log.count(("load", SMALL)) == 1
    for _ in range(manager.max_failures - 1):
        manager.unload()                        # e.g. the idle reaper ran
        planner.respond("tell me a joke")       # small is preferred again, fails again
        assert planner.last_local["model"] == LARGE
    manager.unload()
    loads_before = runtime.log.count(("load", SMALL))
    planner.respond("tell me another joke")
    assert runtime.log.count(("load", SMALL)) == loads_before  # cooling down: not retried
    assert manager.unavailable_reason(SMALL) == "cooling down after failures"


def test_insufficient_ram_skips_local_and_reports_it(path, tmp_path):
    runtime = FakeModelRuntime()
    planner = local_planner(path, runtime, tmp_path, ram_mb=500)
    planner.respond("tell me a joke")
    assert planner.last_route["source"] == "offline"
    assert runtime.log == []
    info = planner.provider_info()
    assert info["local"]["available_ram_mb"] == 500


def test_runtime_not_installed_reports_unconfigured_offline(path, tmp_path):
    planner = local_planner(path, FakeModelRuntime(installed=False), tmp_path)
    reply = planner.respond("tell me a joke")
    assert planner.last_route["source"] == "offline"
    assert "GEMINI_API_KEY" in reply  # offline_unconfigured notice
    from aegis_bridge import AegisBridge
    assert AegisBridge(planner).integrations_state()["local_llm"]["status"] == "NOT INSTALLED"


def test_provider_info_and_bridge_reflect_local_backend(path, tmp_path):
    runtime = FakeModelRuntime(replies={SMALL: "Hey!"})
    planner = local_planner(path, runtime, tmp_path)
    info = planner.provider_info()
    assert info["backends"] == ["scripted", "local", "cloud", "offline"]
    assert info["active_backend"] == "local"
    planner.respond("tell me a joke")
    from aegis_bridge import AegisBridge
    local = AegisBridge(planner).integrations_state()["local_llm"]
    assert local["status"] == "OK" and local["loaded"] == SMALL


def test_disabled_local_models_keep_the_original_chain(path):
    from tests.fakes import offline_planner
    planner = offline_planner(path)  # conftest sets AEGIS_LOCAL_MODELS=0
    assert planner.local_backend is None
    assert planner.provider_info()["backends"] == ["scripted", "cloud", "offline"]
