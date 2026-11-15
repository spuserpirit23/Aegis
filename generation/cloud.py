from typing import Any, Protocol

from .backend import GenerationBackend, GenerationRequest, GenerationResult


class CloudLLMProvider(Protocol):
    def generate(self, request: GenerationRequest) -> Any:
        """Return reply text, a GenerationResult, or ""/None to decline."""


class CloudLLMBackend(GenerationBackend):
    """Provider-neutral adapter for an injected cloud generation client.

    A provider failure (network down, quota, bad key) is reported as a
    declined result carrying the error, so the router can fall through to
    the offline backend instead of the whole turn failing."""

    name = "cloud"

    def __init__(self, provider: CloudLLMProvider | None = None):
        self.provider = provider

    def generate(self, request: GenerationRequest) -> GenerationResult:
        if self.provider is None:
            return GenerationResult(backend=self.name, metadata={"reason": "no provider"})
        try:
            value = self.provider.generate(request)
        except Exception as exc:  # degrade, don't crash the turn
            print(f"[generation] cloud backend failed: {type(exc).__name__}: {exc}")
            return GenerationResult(backend=self.name,
                                    metadata={"error": f"{type(exc).__name__}: {exc}"})
        if isinstance(value, GenerationResult):
            return value
        if isinstance(value, str) and value:
            return GenerationResult(text=value, backend=self.name, handled=True)
        return GenerationResult(backend=self.name, metadata={"reason": "empty response"})
