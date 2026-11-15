"""The common interface every local model runtime implements.

A ModelProvider wraps one model file in one runtime (llama.cpp today; a
llama-server subprocess or anything else later). The ModelManager only
talks to this interface, so swapping runtimes means adding one provider
class, not touching routing, scheduling or the generation chain.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

Message = dict[str, str]  # {"role": "system" | "user" | "assistant", "content": str}


@dataclass(frozen=True)
class ModelSpec:
    """Static description of one local model, from generation/models.yaml."""

    name: str
    path: str
    tier: int                       # 1 = small/fast, higher = larger/better
    n_ctx: int = 2048
    n_threads: int = 4
    n_batch: int = 256
    est_ram_mb: int = 1000          # planning estimate; replace with benchmark data
    max_tokens: int = 160
    temperature: float = 0.7
    top_p: float = 0.9
    repeat_penalty: float = 1.1
    timeout_s: float = 45.0         # wall-clock budget for one generation
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class GenerationParams:
    max_tokens: int
    temperature: float
    top_p: float
    repeat_penalty: float
    timeout_s: float
    stop: tuple[str, ...] = ()

    @classmethod
    def from_spec(cls, spec: ModelSpec, stop: tuple[str, ...] = ()) -> "GenerationParams":
        return cls(spec.max_tokens, spec.temperature, spec.top_p,
                   spec.repeat_penalty, spec.timeout_s, stop)


@dataclass
class ProviderOutput:
    text: str
    truncated: bool = False         # stopped by the timeout, text cut at a sentence end
    completion_tokens: int | None = None


class ModelError(RuntimeError):
    """Base class for local-model failures. Always recoverable by the chain."""


class ModelUnavailable(ModelError):
    """Runtime not installed, file missing, or model cooling down after failures."""


class ModelLoadError(ModelError):
    pass


class InsufficientMemory(ModelError):
    pass


class GenerationTimeout(ModelError):
    pass


class ModelProvider(ABC):
    """One model in one runtime. Not thread-safe: the ModelManager serializes calls."""

    def __init__(self, spec: ModelSpec):
        self.spec = spec

    @classmethod
    @abstractmethod
    def runtime_available(cls) -> bool:
        """True when the runtime library/binary is installed (cheap, no loading)."""

    @classmethod
    def model_available(cls, spec: ModelSpec) -> bool:
        """True when this model can be loaded (cheap, no loading). Default: its
        weights file exists. Providers whose models aren't local files (a model
        server, a remote API) override this."""
        import os
        return os.path.isfile(spec.path)

    @abstractmethod
    def load(self) -> None:
        """Load the weights. Raises ModelLoadError."""

    @abstractmethod
    def unload(self) -> None:
        """Release the weights and native memory. Safe to call when not loaded."""

    @property
    @abstractmethod
    def is_loaded(self) -> bool: ...

    @abstractmethod
    def generate(self, messages: list[Message], params: GenerationParams) -> ProviderOutput:
        """Chat completion. Raises GenerationTimeout or ModelError."""
