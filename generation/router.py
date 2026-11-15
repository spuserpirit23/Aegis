from collections.abc import Iterable

from .backend import GenerationBackend, GenerationRequest, GenerationResult


class GenerationRouter:
    """Try backends in order; the first one that handles the request wins.

    Backends that declined are listed in ``metadata["declined"]`` (with any
    reason or error they gave), so callers can tell "offline because no
    model is configured" from "offline because the model call failed"."""

    def __init__(self, backends: Iterable[GenerationBackend]):
        self.backends = list(backends)

    def generate(self, request: GenerationRequest) -> GenerationResult:
        declined = []
        for backend in self.backends:
            result = backend.generate(request)
            if result.handled:
                if declined:
                    result.metadata = {**(result.metadata or {}), "declined": declined}
                return result
            declined.append({"backend": result.backend, **(result.metadata or {})})
        return GenerationResult(
            backend="none",
            metadata={"reason": "No backend handled the request", "declined": declined},
        )
