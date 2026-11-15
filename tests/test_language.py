"""Language domain: detection, scripted intents, reply-language policy, and
Hindi/English end-to-end through the planner (offline and with a fake model)."""
import os
import re
import tempfile

import pytest

from generation import GenerationRequest
from language import IntentClassifier, LanguageDetector, LanguageEngine, language_instruction
from language.intents import normalize
from language.policy import example_exchange

DEVANAGARI = re.compile(r"[ऀ-ॿ]")
from tests.fakes import FakeClient, offline_planner, online_planner


@pytest.fixture
def path():
    fd, p = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.remove(p)
    yield p
    if os.path.exists(p):
        os.remove(p)


# ------------------------------------------------------------ detector

@pytest.mark.parametrize("text", ["नमस्ते", "नमस्ते, आप कैसे हैं?", "मौसम कैसा है", "हाँ"])
def test_devanagari_is_hindi(text):
    # fasttext alone calls "नमस्ते" Marathi.
    result = LanguageDetector(supported=["en", "hi"]).detect(text)
    assert (result.code, result.script, result.confident) == ("hi", "devanagari", True)


@pytest.mark.parametrize("text", ["aap kaise ho", "kya haal hai", "namaste", "mera naam Sam hai"])
def test_romanized_hindi_is_hindi(text):
    result = LanguageDetector(supported=["en", "hi"]).detect(text)
    assert (result.code, result.raw_backend, result.script) == ("hi", "romanized", "latin")


@pytest.mark.parametrize("text", ["what is the weather in Delhi", "Hello, how are you today?",
                                  "hi there", "I'm working on the rover"])
def test_english_stays_english(text):
    assert LanguageDetector(supported=["en", "hi"]).detect(text).code == "en"


def test_short_ambiguous_text_keeps_conversation_language():
    d = LanguageDetector(default_lang="en", supported=["en", "hi"])
    assert d.detect("ok", previous="hi").code == "hi"
    assert d.detect("ok", previous="hi").confident is False
    assert d.detect("ok").code == "en"
    assert d.detect("", previous="hi").code == "hi"


def test_hindi_heuristics_off_when_hindi_unsupported():
    assert LanguageDetector(supported=["en"]).detect("नमस्ते").raw_backend != "script"


# ------------------------------------------------------------ intents

def test_normalize_drops_punctuation_case_and_address():
    assert normalize("Hello, Aegis!!") == "hello"
    assert normalize("नमस्ते।") == "नमस्ते"
    assert normalize("  Thank   you 🙏 ") == "thank you"


def test_intents_match_whole_utterances_only():
    c = IntentClassifier({"en": {"greeting": ["hello"]}, "hi": {"greeting": ["नमस्ते"]}})
    assert c.match("Hello!").intent == "greeting"
    assert c.match("नमस्ते").language == "hi"
    assert c.match("hello, what's the weather in Delhi?") is None


# ------------------------------------------------------------ policy

def test_hindi_policy_follows_the_users_script():
    # Devanagari in -> pure Hindi in Devanagari.
    deva = language_instruction("hi", "devanagari").lower()
    assert "pure hindi" in deva and "devanagari" in deva and "not hinglish" in deva
    assert language_instruction("hi") == language_instruction("hi", "devanagari")
    # Romanized Hindi in -> romanized Hinglish out, never Devanagari or plain English.
    latin = language_instruction("hi", "latin").lower()
    assert "hinglish" in latin and "roman" in latin
    assert "do not use devanagari" in latin and "plain english" in latin
    assert "latin" in latin
    # No sample sentence for small models to copy verbatim.
    assert '"' not in latin and "e.g." not in latin
    assert "English" in language_instruction("en")
    assert "'fr'" in language_instruction("fr")


def test_example_exchange_only_for_hinglish():
    example = example_exchange("hi", "latin")
    assert [m["role"] for m in example] == ["user", "assistant"]
    assert not any(DEVANAGARI.search(m["content"]) for m in example)
    example[0]["content"] = "mutated"                      # callers get a copy
    assert example_exchange("hi", "latin")[0]["content"] != "mutated"
    assert example_exchange("hi", "devanagari") == [] and example_exchange("en") == []


# ------------------------------------------------------------ engine

class RecordingProvider:
    def __init__(self, reply="model reply"):
        self.reply = reply
        self.requests: list[GenerationRequest] = []

    def generate(self, request):
        self.requests.append(request)
        return self.reply


def test_engine_scripts_known_intents_without_calling_model():
    provider = RecordingProvider()
    engine = LanguageEngine(cloud_provider=provider)
    en = engine.reply("hello")
    hi = engine.reply("नमस्ते")
    assert (en.source, en.lang, en.intent) == ("scripted", "en", "greeting")
    assert (hi.source, hi.lang) == ("scripted", "hi")
    assert "नमस्ते" in hi.text
    assert provider.requests == []


def test_engine_passes_language_and_policy_to_model():
    provider = RecordingProvider()
    engine = LanguageEngine(cloud_provider=provider)
    result = engine.reply("आज दिल्ली में मौसम कैसा है?")
    request = provider.requests[0]
    assert result.source == "llm" and result.lang == "hi"
    assert request.language == "hi"
    assert "pure Hindi" in request.context["language_instruction"]


def test_engine_scripted_switch_sends_intents_to_model():
    provider = RecordingProvider()
    result = LanguageEngine(cloud_provider=provider).reply("hello", context={"scripted": False})
    assert result.source == "llm"
    assert provider.requests[0].context["intent"] == "greeting"


def test_engine_recognised_phrase_beats_low_confidence_guess():
    # "bye" alone is too short for fasttext; the English phrase match decides,
    # even though the conversation so far was Hindi.
    result = LanguageEngine().reply("bye", previous_language="hi")
    assert (result.intent, result.lang, result.text) == ("farewell", "en", "Talk soon.")
    result = LanguageEngine().reply("alvida")
    assert (result.intent, result.lang) == ("farewell", "hi")


def test_engine_without_model_answers_offline():
    result = LanguageEngine().reply("tell me a story", context={"offline_reason": "unconfigured"})
    assert result.source == "offline"
    assert "GEMINI_API_KEY" in result.text


# ------------------------------------------------------------ planner end-to-end

def test_planner_offline_hindi_greeting_and_name_flow(path):
    planner = offline_planner(path)
    greeting = planner.respond("नमस्ते")
    assert "नमस्ते" in greeting and "नाम" in greeting  # asks the guest's name, in Hindi
    assert planner.last_language == "hi"

    ask = planner.respond("मेरा नाम राहुल है")
    assert planner.pending_name == "राहुल"
    assert "राहुल" in ask and "याद" in ask

    done = planner.respond("हाँ")
    assert planner.current_user.display_name == "राहुल"
    assert "राहुल" in done
    assert planner.last_route["source"] == "offline"


def test_planner_offline_english_name_flow_and_known_greeting(path):
    planner = offline_planner(path)
    assert "should i remember you as sam" in planner.respond("my name is Sam").lower()
    assert "sam" in planner.respond("yes").lower()
    assert planner.respond("hello") == "Hello Sam! Good to hear from you."


def test_planner_offline_rejected_name_in_hindi(path):
    planner = offline_planner(path)
    planner.respond("mera naam Sam hai")
    reply = planner.respond("नहीं")
    assert planner.pending_name is None and planner.current_user.is_guest
    assert "नाम" in reply


def test_planner_sends_hindi_policy_to_model(path):
    client = FakeClient("दिल्ली में आज धूप है।")
    planner = online_planner(path, client)
    reply = planner.respond("आज दिल्ली में मौसम कैसा है?")
    assert reply == "दिल्ली में आज धूप है।"
    assert planner.last_route == {"source": "llm", "language": "hi", "intent": None,
                                  "detection": "script", "error": None}
    system = client.calls[0]["system_instruction"]
    assert "[LANGUAGE]" in system and "pure Hindi" in system


def test_planner_sends_english_policy_to_model(path):
    client = FakeClient("It's sunny.")
    planner = online_planner(path, client)
    planner.respond("what is the weather in Delhi today?")
    assert "Reply in English" in client.calls[0]["system_instruction"]


def test_planner_scripted_greeting_skips_model(path):
    client = FakeClient()
    planner = online_planner(path, client)
    assert "what should i call you" in planner.respond("hi").lower()
    assert client.calls == []
    assert planner.last_route["source"] == "scripted"


def test_planner_identity_turn_goes_to_model_not_script(path):
    # "hello" during a name confirmation must not get a canned greeting.
    client = FakeClient("Just to check, should I call you Sam?")
    planner = online_planner(path, client)
    planner.respond("hi, I'm Sam")
    assert len(client.calls) == 1
    assert "[IDENTITY]" in client.calls[0]["system_instruction"]


def test_planner_model_failure_falls_back_offline_in_users_language(path):
    client = FakeClient(ConnectionError("network down"))
    planner = online_planner(path, client)
    reply = planner.respond("आज दिल्ली में मौसम कैसा है?")
    assert planner.last_route["source"] == "offline"
    assert "ConnectionError" in planner.last_generation_error
    assert "मॉडल" in reply  # Hindi "can't reach my model" notice
    # The turn still completed and was recorded.
    assert planner.current_user.turns[-1] == {"role": "assistant", "content": reply}


def test_bridge_reports_language_and_generation_error(path):
    from aegis_bridge import AegisBridge

    planner = online_planner(path, FakeClient(TimeoutError("slow")))
    planner.respond("tell me about the rover")
    bridge = AegisBridge(planner)
    state = bridge.state()
    assert state["language"] == "en"
    assert state["reply_source"] == "offline"
    assert state["pending_action"] is None
    gemini = bridge.integrations_state()["llm"]
    assert gemini["status"].startswith("ERROR")
    assert "TimeoutError" in gemini["last_error"]
