"""Local model runtime: provider interface, routing and RAM-aware scheduling."""
from .config import LocalModelsConfig, build_manager, load_config, local_models_enabled
from .manager import GenerationInfo, ModelManager, available_ram_mb
from .provider import (GenerationParams, GenerationTimeout, InsufficientMemory, ModelError,
                       ModelLoadError, ModelProvider, ModelSpec, ModelUnavailable, ProviderOutput)
from .selector import ModelSelector, RoutingPolicy, Selection

__all__ = [
    "LocalModelsConfig", "build_manager", "load_config", "local_models_enabled",
    "GenerationInfo", "ModelManager", "available_ram_mb",
    "GenerationParams", "GenerationTimeout", "InsufficientMemory", "ModelError",
    "ModelLoadError", "ModelProvider", "ModelSpec", "ModelUnavailable", "ProviderOutput",
    "ModelSelector", "RoutingPolicy", "Selection",
]
