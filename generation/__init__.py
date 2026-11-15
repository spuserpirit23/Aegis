"""The single response-generation abstraction.

A GenerationRouter tries GenerationBackends in order — normally
scripted → local → cloud → offline — and returns the first handled result.
The local backend runs small GGUF models through generation.models
(provider interface, task routing, RAM-aware loading); any other model
backend is just another GenerationBackend placed in the chain.
"""
from .backend import GenerationBackend, GenerationRequest, GenerationResult
from .cloud import CloudLLMBackend
from .local import LocalModelBackend
from .offline import OfflineBackend
from .router import GenerationRouter
from .scripted import ScriptedBackend, render_script

__all__ = [
    "GenerationBackend",
    "GenerationRequest",
    "GenerationResult",
    "ScriptedBackend",
    "CloudLLMBackend",
    "LocalModelBackend",
    "OfflineBackend",
    "GenerationRouter",
    "render_script",
]
