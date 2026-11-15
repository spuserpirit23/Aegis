"""Example custom model provider: run Aegis's local models through Ollama.

Ollama (https://ollama.com) serves models over HTTP on localhost:11434.
This provider implements generation.models.provider.ModelProvider, so the
existing ModelManager, task router and generation chain use it unchanged.
Select it in a models config with:

    runtime: "examples/ollama_provider/ollama_provider.py:OllamaProvider"

Per model, `ollama_model` names the Ollama tag (e.g. qwen2.5:1.5b) and
`host` the server (default http://localhost:11434).

Differences from llama.cpp worth knowing:
  - models aren't files, so model_available() is True and load() asks the
    server whether the model is pulled;
  - Ollama holds the weights in its own process: est_ram_mb in Aegis's
    config can't measure them, so set reserve_mb with that in mind;
  - unload() asks Ollama to free the model (keep_alive: 0).
"""
from __future__ import annotations

import requests

from aegis.models import (GenerationParams, GenerationTimeout, Message, ModelError,
                                        ModelLoadError, ModelProvider, ModelSpec, ProviderOutput)

DEFAULT_HOST = "http://localhost:11434"


class OllamaProvider(ModelProvider):
    http = None          # tests set a fake session here; None = a real requests.Session

    def __init__(self, spec: ModelSpec):
        super().__init__(spec)
        self.host = str(spec.extra.get("host", DEFAULT_HOST)).rstrip("/")
        self.model = str(spec.extra.get("ollama_model", spec.name))
        self.session = type(self).http or requests.Session()
        self._loaded = False

    @classmethod
    def runtime_available(cls) -> bool:
        return True                      # only needs `requests`; the server is checked in load()

    @classmethod
    def model_available(cls, spec: ModelSpec) -> bool:
        return True                      # not a file: load() reports a missing model clearly

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    def load(self) -> None:
        try:
            r = self.session.get(f"{self.host}/api/tags", timeout=5)
            r.raise_for_status()
            tags = {m.get("name") for m in r.json().get("models", [])}
        except requests.RequestException as exc:
            raise ModelLoadError(f"Ollama not reachable at {self.host}: {exc}") from exc
        if self.model not in tags and f"{self.model}:latest" not in tags:
            raise ModelLoadError(f"Ollama has no model '{self.model}'; run: ollama pull {self.model}")
        self._loaded = True

    def unload(self) -> None:
        if not self._loaded:
            return
        self._loaded = False
        try:   # best effort: ask the server to free the weights now
            self.session.post(f"{self.host}/api/generate",
                              json={"model": self.model, "keep_alive": 0}, timeout=5)
        except requests.RequestException:
            pass

    def generate(self, messages: list[Message], params: GenerationParams) -> ProviderOutput:
        if not self._loaded:
            raise ModelError("model is not loaded")
        body = {"model": self.model, "messages": messages, "stream": False,
                "options": {"num_predict": params.max_tokens, "temperature": params.temperature,
                            "top_p": params.top_p, "repeat_penalty": params.repeat_penalty,
                            **({"stop": list(params.stop)} if params.stop else {})}}
        try:
            r = self.session.post(f"{self.host}/api/chat", json=body, timeout=params.timeout_s)
            r.raise_for_status()
            data = r.json()
        except requests.Timeout as exc:
            raise GenerationTimeout(f"Ollama took longer than {params.timeout_s:.0f}s") from exc
        except (requests.RequestException, ValueError) as exc:
            raise ModelError(f"Ollama request failed: {exc}") from exc
        text = ((data.get("message") or {}).get("content") or "").strip()
        return ProviderOutput(text, truncated=data.get("done_reason") == "length",
                              completion_tokens=data.get("eval_count"))
