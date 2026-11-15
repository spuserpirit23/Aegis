"""Unit tests for the local-model runtime: routing, scheduling, the llama.cpp
provider (against a fake Llama class) and the LocalModelBackend."""
import os

import pytest

from generation import (CloudLLMBackend, GenerationRequest, GenerationRouter, LocalModelBackend,
                        OfflineBackend)
from generation.local import clean_reply, language_matches
from generation.models import (GenerationParams, GenerationTimeout, InsufficientMemory,
                               ModelError, ModelLoadError, ModelManager, ModelSpec,
                               ModelUnavailable, build_manager, load_config)
from generation.models.llama_cpp import LlamaCppProvider, cut_at_sentence
from generation.models.selector import TASK_COMPLEX, TASK_HINDI, TASK_SIMPLE, TASK_TOOLS
from tests.fakes import LARGE, SMALL, FakeModelRuntime, write_models_config


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def config(tmp_path):
    return load_config(write_models_config(tmp_path))


def make(config, runtime, ram_mb=8000, **kwargs):
    return build_manager(config, runtime.provider_cls, ram_probe=lambda: ram_mb, **kwargs)


# ------------------------------------------------------------ config

def test_shipped_config_loads_both_qwen_models():
    cfg = load_config()
    assert set(cfg.specs) == {SMALL, LARGE}
    assert cfg.specs[SMALL].tier < cfg.specs[LARGE].tier
    assert cfg.specs[SMALL].path.endswith(".gguf")
    assert (cfg.policy.small, cfg.policy.large) == (SMALL, LARGE)


def test_config_rejects_routing_to_unknown_model(tmp_path):
    path = tmp_path / "bad.yaml"
    path.write_text("models: {a: {file: a.gguf}}\nrouting: {small: a, large: nope}\n")
    with pytest.raises(ValueError):
        load_config(str(path))


# ------------------------------------------------------------ selector

@pytest.mark.parametrize("text,lang,task", [
    ("hey, how's it going", "en", TASK_COMPLEX),            # "how" is a reasoning word
    ("tell me a joke", "en", TASK_SIMPLE),
    ("explain gravity to me", "en", TASK_COMPLEX),
    ("i want you to tell me a long story about a rover that goes to mars and back home", "en",
     TASK_COMPLEX),
    ("आज तुम क्या कर रहे हो", "hi", TASK_HINDI),
    ("aaj kya chal raha hai", "hi", TASK_HINDI),
    ("what's the weather in Delhi", "en", TASK_TOOLS),
    ("delhi ka mausam batao", "hi", TASK_TOOLS),
    # Devanagari single-word markers (vowel signs must not split the word).
    ("आज मौसम कैसा है?", "hi", TASK_TOOLS),
    ("कल बारिश होगी क्या", "hi", TASK_TOOLS),
    ("आज मौसमी फल कौन से हैं", "hi", TASK_HINDI),      # "मौसमी" is not "मौसम"
])
def test_selector_classifies_tasks_deterministically(config, text, lang, task):
    _, selector = make(config, FakeModelRuntime())
    assert selector.classify(text, lang) == task
    assert selector.classify(text, lang) == task  # same input, same answer


def test_selector_picks_model_by_task(config):
    _, selector = make(config, FakeModelRuntime())
    usable = [SMALL, LARGE]
    assert selector.select("tell me a joke", "en", loaded=None, usable=usable).candidates == (SMALL, LARGE)
    assert selector.select("explain gravity", "en", loaded=None, usable=usable).candidates == (LARGE, SMALL)
    assert selector.select("नमस्ते दोस्त, सुनो", "hi", loaded=None, usable=usable).candidates == (LARGE,)


def test_selector_reuses_resident_model_that_is_good_enough(config):
    _, selector = make(config, FakeModelRuntime())
    # Large is loaded; a simple task doesn't swap down to small.
    sel = selector.select("tell me a joke", "en", loaded=LARGE, usable=[SMALL, LARGE])
    assert sel.candidates[0] == LARGE
    # Small is loaded; a Hindi task still needs large.
    sel = selector.select("आज क्या हाल है दोस्त", "hi", loaded=SMALL, usable=[SMALL, LARGE])
    assert sel.candidates == (LARGE,)


def test_selector_downgrade_rules_and_ram(config):
    _, selector = make(config, FakeModelRuntime())
    # Large unusable: complex may downgrade, Hindi may not (config default).
    assert selector.select("explain gravity", "en", loaded=None, usable=[SMALL]).candidates == (SMALL,)
    hindi = selector.select("आज क्या हाल है दोस्त", "hi", loaded=None, usable=[SMALL])
    assert hindi.candidates == () and "unavailable" in hindi.reason
    # Large doesn't fit in RAM.
    sel = selector.select("explain gravity", "en", loaded=None, usable=[SMALL, LARGE],
                          fits=lambda n: n != LARGE)
    assert sel.candidates == (SMALL,) and "not enough RAM" in sel.reason


# ------------------------------------------------------------ manager

def test_manager_keeps_one_model_resident(config):
    runtime = FakeModelRuntime()
    manager, _ = make(config, runtime)
    manager.generate(SMALL, [{"role": "user", "content": "hi"}])
    manager.generate(SMALL, [{"role": "user", "content": "hi"}])
    manager.generate(LARGE, [{"role": "user", "content": "hi"}])
    assert runtime.log == [("load", SMALL), ("generate", SMALL), ("generate", SMALL),
                           ("unload", SMALL), ("load", LARGE), ("generate", LARGE)]
    assert manager.loaded_name == LARGE
    assert manager.stats[SMALL].loads == 1 and manager.stats[SMALL].generations == 2


def test_manager_refuses_load_without_ram_headroom(config):
    runtime = FakeModelRuntime()
    est = config.specs[LARGE].est_ram_mb
    manager, _ = make(config, runtime, ram_mb=est + config.reserve_mb - 1)
    assert not manager.fits(LARGE)
    with pytest.raises(InsufficientMemory):
        manager.acquire(LARGE)
    assert manager.loaded_name is None and ("load", LARGE) not in runtime.log


def test_manager_fits_counts_memory_freed_by_unloading_current(config):
    runtime = FakeModelRuntime()
    small = config.specs[SMALL].est_ram_mb
    large = config.specs[LARGE].est_ram_mb
    free = {"mb": 10_000}
    manager, _ = build_manager(config, runtime.provider_cls, ram_probe=lambda: free["mb"])
    manager.acquire(SMALL)
    free["mb"] = large + config.reserve_mb - small   # only fits once small is unloaded
    assert manager.fits(LARGE)


def test_unknown_free_ram_does_not_block_loading(config):
    manager, _ = make(config, FakeModelRuntime(), ram_mb=None)
    assert manager.fits(LARGE)
    manager.acquire(LARGE)
    assert manager.loaded_name == LARGE


def test_manager_reports_missing_runtime_and_files(tmp_path):
    cfg = load_config(write_models_config(tmp_path, files=(SMALL,)))
    manager, _ = make(cfg, FakeModelRuntime())
    assert manager.usable() == [SMALL]
    assert manager.unavailable_reason(LARGE) == "model file missing"
    manager, _ = make(cfg, FakeModelRuntime(installed=False))
    assert manager.usable() == []
    assert manager.unavailable_reason(SMALL) == "runtime not installed"
    with pytest.raises(ModelUnavailable):
        manager.acquire(SMALL)


def test_load_failures_trigger_cooldown_then_recover(config):
    runtime = FakeModelRuntime(load_errors={SMALL: OSError("corrupt file")})
    clock = Clock()
    manager, _ = make(config, runtime, clock=clock)
    for _ in range(config.max_failures):
        with pytest.raises(ModelLoadError):
            manager.acquire(SMALL)
    assert manager.unavailable_reason(SMALL) == "cooling down after failures"
    assert SMALL not in manager.usable()
    clock.now += config.cooldown_s + 1
    del runtime.load_errors[SMALL]
    assert manager.unavailable_reason(SMALL) is None
    manager.acquire(SMALL)
    assert manager.loaded_name == SMALL


def test_generation_failure_unloads_model(config):
    runtime = FakeModelRuntime(replies={SMALL: RuntimeError("llama_decode returned -1")})
    manager, _ = make(config, runtime)
    with pytest.raises(ModelError, match="llama_decode"):
        manager.generate(SMALL, [{"role": "user", "content": "hi"}])
    assert manager.loaded_name is None
    assert ("unload", SMALL) in runtime.log
    assert manager.stats[SMALL].generation_failures == 1
    # Recovers on the next call: reloads and answers.
    runtime.replies[SMALL] = "Back again."
    output, info = manager.generate(SMALL, [{"role": "user", "content": "hi"}])
    assert output.text == "Back again." and info.load_s is not None


def test_idle_model_is_unloaded(config):
    runtime = FakeModelRuntime()
    clock = Clock()
    manager, _ = make(config, runtime, clock=clock)
    manager.idle_unload_s = 60
    manager.generate(SMALL, [{"role": "user", "content": "hi"}])
    clock.now += 59
    assert manager.reap_idle() is False and manager.loaded_name == SMALL
    clock.now += 2
    assert manager.reap_idle() is True and manager.loaded_name is None


def test_preload_and_status(config):
    runtime = FakeModelRuntime()
    manager, _ = make(config, runtime)
    manager.preload(SMALL, background=False)
    status = manager.status()
    assert status["loaded"] == SMALL
    assert status["models"][SMALL]["loads"] == 1
    assert status["models"][LARGE]["unavailable"] is None


# ------------------------------------------------------------ llama.cpp provider

class FakeLlama:
    instances = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.chunks = ["Hello", " there.", " How", " are you?"]
        self.error = None
        self.delay = None
        self.finish_reason = "stop"
        FakeLlama.instances.append(self)

    def create_chat_completion(self, **kwargs):
        self.request = kwargs
        if self.error:
            raise self.error
        for chunk in self.chunks:
            if self.delay:
                self.delay()
            yield {"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}
        # llama-cpp-python ends a stream with an empty delta carrying the reason.
        yield {"choices": [{"delta": {}, "finish_reason": self.finish_reason}]}

    def close(self):
        self.closed = True


def spec_for(tmp_path, **kw):
    path = tmp_path / "m.gguf"
    path.write_bytes(b"GGUF")
    return ModelSpec(name="m", path=str(path), tier=1, **kw)


def params(timeout_s=30.0):
    return GenerationParams(64, 0.7, 0.9, 1.1, timeout_s)


def test_llama_provider_load_generate_unload(tmp_path):
    provider = LlamaCppProvider(spec_for(tmp_path, n_ctx=1024, n_threads=3), llama_cls=FakeLlama)
    provider.load()
    llm = provider._llm
    assert provider.is_loaded
    assert llm.kwargs["n_ctx"] == 1024 and llm.kwargs["n_threads"] == 3
    assert llm.kwargs["use_mlock"] is False
    out = provider.generate([{"role": "user", "content": "hi"}], params())
    assert out.text == "Hello there. How are you?" and not out.truncated
    assert llm.request["stream"] is True and llm.request["max_tokens"] == 64
    provider.unload()
    assert not provider.is_loaded and llm.closed  # native memory released via close()
    provider.unload()  # idempotent


def test_llama_provider_missing_file_and_bad_load(tmp_path):
    with pytest.raises(ModelLoadError, match="not found"):
        LlamaCppProvider(ModelSpec("m", str(tmp_path / "nope.gguf"), 1), llama_cls=FakeLlama).load()

    def explode(**kwargs):
        raise ValueError("failed to load model")

    provider = LlamaCppProvider(spec_for(tmp_path), llama_cls=explode)
    with pytest.raises(ModelLoadError, match="failed to load model"):
        provider.load()
    assert not provider.is_loaded


def ticking_clock(step=10.0):
    ticks = iter(range(1000))
    return lambda: next(ticks) * step


def test_llama_provider_timeout_keeps_complete_sentences(tmp_path):
    provider = LlamaCppProvider(spec_for(tmp_path), llama_cls=FakeLlama, clock=ticking_clock())
    provider.load()
    out = provider.generate([{"role": "user", "content": "hi"}], params(timeout_s=15))
    assert out.truncated and out.text == "Hello there."


def test_llama_provider_timeout_without_sentence_raises(tmp_path):
    provider = LlamaCppProvider(spec_for(tmp_path), llama_cls=FakeLlama, clock=ticking_clock())
    provider.load()
    provider._llm.chunks = ["Hello", " there", " friend"]
    with pytest.raises(GenerationTimeout):
        provider.generate([{"role": "user", "content": "hi"}], params(timeout_s=15))


def test_llama_provider_max_tokens_drops_dangling_sentence(tmp_path):
    provider = LlamaCppProvider(spec_for(tmp_path), llama_cls=FakeLlama)
    provider.load()
    provider._llm.chunks = ["Hello", " there.", " How", " are"]
    provider._llm.finish_reason = "length"
    out = provider.generate([{"role": "user", "content": "hi"}], params())
    assert out.truncated and out.text == "Hello there."
    # No complete sentence at all: keep the text rather than return nothing.
    provider._llm.chunks = ["Hello", " there", " friend"]
    out = provider.generate([{"role": "user", "content": "hi"}], params())
    assert out.truncated and out.text == "Hello there friend"


def test_llama_provider_runtime_error_becomes_model_error(tmp_path):
    provider = LlamaCppProvider(spec_for(tmp_path), llama_cls=FakeLlama)
    provider.load()
    provider._llm.error = RuntimeError("llama_decode returned -3")
    with pytest.raises(ModelError, match="llama_decode"):
        provider.generate([{"role": "user", "content": "hi"}], params())


def test_cut_at_sentence_handles_hindi_danda():
    assert cut_at_sentence("मैं ठीक हूँ। आप कैसे") == "मैं ठीक हूँ।"
    assert cut_at_sentence("no end here") == ""


# ------------------------------------------------------------ backend

def backend_for(config, runtime, **kwargs):
    manager, selector = make(config, runtime)
    return LocalModelBackend(manager, selector, **kwargs)


def req(text, lang="en", **context):
    return GenerationRequest(text, lang, context)


def test_backend_answers_with_routing_metadata(config):
    runtime = FakeModelRuntime(replies={SMALL: "Aegis: Sure, here's one."})
    result = backend_for(config, runtime).generate(req("tell me a joke"))
    assert result.handled and result.backend == "local"
    assert result.text == "Sure, here's one."   # speaker prefix stripped
    assert result.metadata["model"] == SMALL and result.metadata["task"] == TASK_SIMPLE


def test_backend_never_answers_directives(config):
    runtime = FakeModelRuntime()
    result = backend_for(config, runtime).generate(
        req("yes", directive={"intent": "action_done", "slots": {}}))
    assert not result.handled and runtime.log == []


def test_backend_falls_back_to_next_candidate_on_failure(config):
    runtime = FakeModelRuntime(replies={LARGE: RuntimeError("boom"), SMALL: "Gravity pulls."})
    result = backend_for(config, runtime).generate(req("explain gravity"))
    assert result.handled and result.metadata["model"] == SMALL
    assert "boom" in result.metadata["attempts"][0]


def test_backend_rejects_wrong_script_and_foreign_identity(config):
    runtime = FakeModelRuntime(replies={LARGE: "I am fine, thank you."})
    result = backend_for(config, runtime).generate(req("आप कैसे हैं दोस्त", "hi",
                                                       reply_style="devanagari"))
    assert not result.handled and "not in hi" in result.metadata["error"]

    leak = "I am Qwen, created by Alibaba Cloud."
    runtime = FakeModelRuntime(replies={SMALL: leak, LARGE: leak})
    result = backend_for(config, runtime).generate(req("who are you"))
    assert not result.handled and "identity" in result.metadata["error"]
    # One model leaking doesn't block the other from answering.
    runtime = FakeModelRuntime(replies={SMALL: leak, LARGE: "I'm Aegis."})
    result = backend_for(config, runtime).generate(req("who are you"))
    assert result.handled and result.text == "I'm Aegis."


def test_backend_defers_tool_requests_to_cloud_only_when_available(config):
    runtime = FakeModelRuntime(replies={LARGE: "I can't check the weather right now."})
    with_cloud = backend_for(config, runtime, cloud_available=lambda: True)
    assert not with_cloud.generate(req("what's the weather in Delhi")).handled
    assert runtime.generated_by() == []
    without_cloud = backend_for(config, runtime, cloud_available=lambda: False)
    assert without_cloud.generate(req("what's the weather in Delhi")).handled


def test_backend_declines_when_nothing_usable(tmp_path):
    cfg = load_config(write_models_config(tmp_path, files=()))
    result = backend_for(cfg, FakeModelRuntime()).generate(req("hello there friend"))
    assert not result.handled and result.metadata["reason"] == "no local model usable"


def test_language_validation_rules():
    assert language_matches("नमस्ते, कैसे हो?", "hi", "devanagari")
    assert not language_matches("Namaste, kaise ho?", "hi", "devanagari")
    assert language_matches("Haan main theek hoon", "hi", "latin")
    assert not language_matches("हाँ मैं ठीक हूँ", "hi", "latin")
    assert language_matches("All good here.", "en", None)
    assert not language_matches("...", "en", None)
    assert clean_reply('  "Assistant: hello"  ') == "hello"


# ------------------------------------------------------------ chain

SCRIPTS = {"en": {"offline_unavailable": "Model unavailable."}}


class Cloud:
    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def generate(self, request):
        self.calls += 1
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def chain(config, runtime, cloud):
    return GenerationRouter([backend_for(config, runtime), CloudLLMBackend(cloud),
                             OfflineBackend(SCRIPTS)])


def test_chain_local_first_then_cloud_then_offline(config):
    cloud = Cloud("cloud reply")
    ok = chain(config, FakeModelRuntime(replies={SMALL: "local reply"}), cloud).generate(
        req("tell me a joke"))
    assert (ok.backend, ok.text, cloud.calls) == ("local", "local reply", 0)

    broken = FakeModelRuntime(replies={SMALL: RuntimeError("x"), LARGE: RuntimeError("y")})
    fell = chain(config, broken, cloud).generate(req("tell me a joke"))
    assert (fell.backend, fell.text) == ("cloud", "cloud reply")
    assert fell.metadata["declined"][0]["backend"] == "local"

    dead = chain(config, broken, Cloud(ConnectionError("down"))).generate(
        req("tell me a joke", offline_reason="unavailable"))
    assert (dead.backend, dead.text) == ("offline", "Model unavailable.")
