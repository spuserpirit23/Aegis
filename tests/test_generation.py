from generation import (
    CloudLLMBackend,
    GenerationBackend,
    GenerationRequest,
    GenerationResult,
    GenerationRouter,
    OfflineBackend,
    ScriptedBackend,
    render_script,
)


class RecordingBackend(GenerationBackend):
    def __init__(self, name, handled, text):
        self.name = name
        self.handled = handled
        self.text = text
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        return GenerationResult(
            text=self.text if self.handled else "",
            backend=self.name,
            handled=self.handled,
        )


def request(**context):
    return GenerationRequest(text="hello", language="en", context=context)


SCRIPTS = {
    "en": {
        "greeting": {"known": "Hello {name}!", "guest": "Hello! Who are you?", "default": "Hello!"},
        "thanks": "You're welcome.",
        "confirm_name": "Should I remember you as {name}?",
        "offline_unconfigured": "No model configured.",
        "offline_unavailable": "Model unavailable.",
    },
    "hi": {"greeting": "नमस्ते!", "offline_unavailable": "मॉडल उपलब्ध नहीं है।"},
}


# ------------------------------------------------------------ router

def test_scripted_response_short_circuits_cloud():
    scripted = ScriptedBackend({"en": {"greeting": "Hello!"}})
    cloud = RecordingBackend("cloud", True, "cloud")
    result = GenerationRouter([scripted, cloud]).generate(
        GenerationRequest("hello", "en", {"intent": "greeting"})
    )
    assert result.handled is True
    assert result.backend == "scripted"
    assert result.text == "Hello!"
    assert cloud.calls == 0


def test_cloud_handles_after_scripted_declines():
    cloud = RecordingBackend("cloud", True, "cloud reply")
    result = GenerationRouter([ScriptedBackend(), cloud]).generate(request())
    assert result.backend == "cloud"
    assert result.text == "cloud reply"
    assert cloud.calls == 1
    assert result.metadata["declined"] == [{"backend": "scripted"}]


def test_router_returns_clean_failure_when_no_backend_handles():
    result = GenerationRouter(
        [RecordingBackend("scripted", False, ""), RecordingBackend("cloud", False, "")]
    ).generate(request())
    assert result.handled is False
    assert result.text == ""
    assert result.backend == "none"
    assert result.metadata["reason"] == "No backend handled the request"


# ------------------------------------------------------------ scripted

def test_scripted_variants_and_slots():
    backend = ScriptedBackend(SCRIPTS)
    known = backend.generate(request(intent="greeting", variants=("known",), slots={"name": "Sam"}))
    guest = backend.generate(request(intent="greeting", variants=("guest",)))
    # A variant whose placeholder can't be filled is skipped, never "Hello !".
    unnamed = backend.generate(request(intent="greeting", variants=("known",), slots={}))
    assert known.text == "Hello Sam!"
    assert guest.text == "Hello! Who are you?"
    assert unnamed.text == "Hello!"


def test_scripted_respects_allowed_intents_and_turn_switch():
    backend = ScriptedBackend(SCRIPTS, intents={"greeting"})
    assert not backend.generate(request(intent="thanks")).handled
    assert not backend.generate(request(intent="greeting", scripted=False)).handled
    assert backend.generate(request(intent="greeting")).handled


def test_scripted_declines_languages_without_scripts():
    # A model may still answer French; don't reply in English from a script.
    result = ScriptedBackend(SCRIPTS).generate(
        GenerationRequest("bonjour", "fr", {"intent": "greeting"}))
    assert not result.handled


def test_render_script_missing_entry_is_empty():
    assert render_script(SCRIPTS, "en", "nope") == ""
    assert render_script(SCRIPTS, "xx", "greeting") == ""


# ------------------------------------------------------------ cloud

def test_cloud_backend_is_provider_agnostic():
    class FakeProvider:
        def generate(self, request):
            return "provider response"

    result = CloudLLMBackend(FakeProvider()).generate(request())
    assert result.handled is True
    assert result.backend == "cloud"
    assert result.text == "provider response"


def test_cloud_failure_declines_with_error_and_offline_answers():
    class BrokenProvider:
        def generate(self, request):
            raise ConnectionError("network down")

    router = GenerationRouter([CloudLLMBackend(BrokenProvider()), OfflineBackend(SCRIPTS)])
    result = router.generate(request(offline_reason="unavailable"))
    assert result.handled and result.backend == "offline"
    assert result.text == "Model unavailable."
    assert result.metadata["declined"][0]["error"] == "ConnectionError: network down"


# ------------------------------------------------------------ offline

def test_offline_prefers_directive_then_intent_then_notice():
    offline = OfflineBackend(SCRIPTS)
    directive = {"intent": "confirm_name", "slots": {"name": "Sam"}}
    assert offline.generate(request(directive=directive, intent="greeting")).text == \
        "Should I remember you as Sam?"
    assert offline.generate(request(intent="thanks")).text == "You're welcome."
    assert offline.generate(request(offline_reason="unconfigured")).text == "No model configured."


def test_offline_uses_request_language_or_default():
    offline = OfflineBackend(SCRIPTS, default_language="en")
    hindi = offline.generate(GenerationRequest("नमस्ते", "hi", {"intent": "greeting"}))
    french = offline.generate(GenerationRequest("salut", "fr", {"intent": "thanks"}))
    assert hindi.text == "नमस्ते!"
    assert french.text == "You're welcome."


def test_offline_never_returns_empty_text():
    result = OfflineBackend({}).generate(request())
    assert result.handled and result.text
