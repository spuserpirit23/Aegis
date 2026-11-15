"""Opt-in tests against a real GGUF model through llama-cpp-python.

Skipped unless AEGIS_TEST_GGUF names a model file, e.g.
    set AEGIS_TEST_GGUF=models\\qwen2.5-0.5b-instruct-q4_k_m.gguf   (Windows)
    AEGIS_TEST_GGUF=models/qwen2.5-0.5b-instruct-q4_k_m.gguf pytest tests/test_local_real_model.py
These check that the real runtime loads, answers, unloads and releases
memory, and recovers after a failure. They don't judge reply quality.
"""
import gc
import os

import pytest

from generation.models import GenerationParams, ModelError, ModelManager, ModelSpec
from generation.models.llama_cpp import LlamaCppProvider

GGUF = os.environ.get("AEGIS_TEST_GGUF", "")
pytestmark = pytest.mark.skipif(
    not (GGUF and os.path.isfile(GGUF) and LlamaCppProvider.runtime_available()),
    reason="set AEGIS_TEST_GGUF to a GGUF file and install llama-cpp-python")


def rss_mb():
    psutil = pytest.importorskip("psutil")
    gc.collect()
    return psutil.Process().memory_info().rss / 2**20


@pytest.fixture
def spec():
    return ModelSpec(name="real", path=GGUF, tier=1, n_ctx=1024, n_threads=os.cpu_count() or 4,
                     max_tokens=48, timeout_s=120, est_ram_mb=100)


def test_real_model_answers_and_releases_memory(spec):
    before = rss_mb()
    provider = LlamaCppProvider(spec)
    provider.load()
    loaded = rss_mb()
    out = provider.generate(
        [{"role": "system", "content": "You are Aegis. Reply in one short English sentence."},
         {"role": "user", "content": "Say hello."}],
        GenerationParams(48, 0.2, 0.9, 1.1, 120))
    assert out.text.strip()
    provider.unload()
    after = rss_mb()
    print(f"\nRSS before {before:.0f} MB, loaded {loaded:.0f} MB, after unload {after:.0f} MB")
    assert loaded > before
    # Most of what loading added must be returned (mmap pages, KV cache, context).
    assert after - before < 0.5 * (loaded - before)


def test_real_manager_recovers_after_generation_failure(spec):
    manager = ModelManager({"real": spec}, LlamaCppProvider, reserve_mb=0, idle_unload_s=0)
    provider, _ = manager.acquire("real")
    original = provider._llm.create_chat_completion

    def broken(**kwargs):
        raise RuntimeError("simulated llama_decode failure")

    provider._llm.create_chat_completion = broken
    with pytest.raises(ModelError):
        manager.generate("real", [{"role": "user", "content": "hi"}])
    assert manager.loaded_name is None          # unloaded after the failure
    output, info = manager.generate("real", [{"role": "user", "content": "Say hi."}])
    assert output.text.strip() and info.load_s is not None  # fresh load, working again
    del original
    manager.close()
