"""In-process llama.cpp runtime (llama-cpp-python) for GGUF models.

Limits of running in-process, by design for now:
- A Python-level failure is recovered (the model is unloaded and the chain
  falls through to cloud/offline). A native crash (segfault) inside
  llama.cpp takes the whole process down; process isolation would need a
  llama-server provider behind the same ModelProvider interface.
- The timeout is checked between streamed tokens. Prompt evaluation before
  the first token cannot be interrupted, so keep prompts short.
"""
import gc
import importlib.util
import os
import re
import time

from .provider import (GenerationParams, GenerationTimeout, Message, ModelError, ModelLoadError,
                       ModelProvider, ModelSpec, ProviderOutput)

_SENTENCE_END = re.compile(r"[.!?।॥](?=\s|$)")


def cut_at_sentence(text: str) -> str:
    """Trim partial output to its last complete sentence ("" if there is none)."""
    ends = list(_SENTENCE_END.finditer(text))
    return text[: ends[-1].end()].strip() if ends else ""


class LlamaCppProvider(ModelProvider):
    def __init__(self, spec: ModelSpec, llama_cls=None, clock=time.monotonic):
        super().__init__(spec)
        self._llama_cls = llama_cls      # injectable for tests
        self._clock = clock
        self._llm = None

    @classmethod
    def runtime_available(cls) -> bool:
        return importlib.util.find_spec("llama_cpp") is not None

    @property
    def is_loaded(self) -> bool:
        return self._llm is not None

    def load(self) -> None:
        if self._llm is not None:
            return
        if not os.path.isfile(self.spec.path):
            raise ModelLoadError(f"model file not found: {self.spec.path}")
        llama_cls = self._llama_cls
        if llama_cls is None:
            try:
                from llama_cpp import Llama
            except ImportError as exc:
                raise ModelLoadError("llama-cpp-python is not installed") from exc
            llama_cls = Llama
        try:
            self._llm = llama_cls(
                model_path=self.spec.path,
                n_ctx=self.spec.n_ctx,
                n_threads=self.spec.n_threads,
                n_batch=self.spec.n_batch,
                use_mmap=bool(self.spec.extra.get("use_mmap", True)),
                use_mlock=False,
                verbose=bool(self.spec.extra.get("verbose", False)),
            )
        except Exception as exc:
            self._llm = None
            raise ModelLoadError(f"{type(exc).__name__}: {exc}") from exc

    def unload(self) -> None:
        llm, self._llm = self._llm, None
        if llm is None:
            return
        close = getattr(llm, "close", None)   # frees the native context and weights
        if callable(close):
            try:
                close()
            except Exception:
                pass
        del llm
        gc.collect()

    def generate(self, messages: list[Message], params: GenerationParams) -> ProviderOutput:
        if self._llm is None:
            raise ModelError("model is not loaded")
        deadline = self._clock() + params.timeout_s
        parts: list[str] = []
        tokens = 0
        timed_out = False
        finish_reason = None
        try:
            stream = self._llm.create_chat_completion(
                messages=messages,
                max_tokens=params.max_tokens,
                temperature=params.temperature,
                top_p=params.top_p,
                repeat_penalty=params.repeat_penalty,
                stop=list(params.stop) or None,
                stream=True,
            )
            for chunk in stream:
                choice = chunk["choices"][0]
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta", {}).get("content")
                if delta:
                    parts.append(delta)
                    tokens += 1
                if self._clock() > deadline:
                    timed_out = True
                    break
        except Exception as exc:
            raise ModelError(f"{type(exc).__name__}: {exc}") from exc

        text = "".join(parts).strip()
        if timed_out:
            partial = cut_at_sentence(text)
            if not partial:
                raise GenerationTimeout(f"no complete sentence within {params.timeout_s:.0f}s")
            return ProviderOutput(partial, truncated=True, completion_tokens=tokens)
        if finish_reason == "length":
            # Hit max_tokens mid-thought: drop the dangling half-sentence so it
            # isn't spoken. With no complete sentence, keep what there is.
            partial = cut_at_sentence(text)
            return ProviderOutput(partial or text, truncated=True, completion_tokens=tokens)
        return ProviderOutput(text, completion_tokens=tokens)
