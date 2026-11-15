"""Load generation/models.yaml into specs, a routing policy and a manager."""
import os
from dataclasses import dataclass, field
from typing import Any

import yaml

from .manager import ModelManager
from .provider import ModelProvider, ModelSpec
from .selector import ModelSelector, RoutingPolicy

_PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_CONFIG = os.path.join(_PROJECT_DIR, "generation", "models.yaml")

ENABLE_ENV = "AEGIS_LOCAL_MODELS"
DIR_ENV = "AEGIS_MODELS_DIR"
CONFIG_ENV = "AEGIS_MODELS_CONFIG"

_SPEC_KEYS = {"n_ctx", "n_threads", "n_batch", "est_ram_mb", "max_tokens", "temperature",
              "top_p", "repeat_penalty", "timeout_s"}


@dataclass
class LocalModelsConfig:
    specs: dict[str, ModelSpec]
    policy: RoutingPolicy
    reserve_mb: int = 600
    idle_unload_s: float = 600.0
    preload: str = ""
    max_failures: int = 3
    cooldown_s: float = 300.0
    history_turns: int = 6
    raw: dict[str, Any] = field(default_factory=dict)


def local_models_enabled(env=os.environ) -> bool:
    return env.get(ENABLE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def load_config(path: str | None = None, env=os.environ) -> LocalModelsConfig:
    path = path or env.get(CONFIG_ENV) or DEFAULT_CONFIG
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    models_dir = env.get(DIR_ENV) or raw.get("models_dir", "models")
    if not os.path.isabs(models_dir):
        models_dir = os.path.join(_PROJECT_DIR, models_dir)

    specs: dict[str, ModelSpec] = {}
    for name, entry in (raw.get("models") or {}).items():
        entry = dict(entry or {})
        known = {k: entry.pop(k) for k in list(entry) if k in _SPEC_KEYS}
        # Not every runtime uses files (e.g. a model server): default to the name.
        file = entry.pop("file", name)
        tier = int(entry.pop("tier", 1))
        specs[name] = ModelSpec(name=name, path=os.path.join(models_dir, file), tier=tier,
                                extra=entry, **known)

    routing = raw.get("routing") or {}
    policy = RoutingPolicy(
        small=routing["small"],
        large=routing["large"],
        long_input_words=int(routing.get("long_input_words", 14)),
        complex_markers=tuple(str(m) for m in routing.get("complex_markers", [])),
        tool_markers=tuple(str(m) for m in routing.get("tool_markers", [])),
        downgrade=dict(routing.get("downgrade") or {}),
    )
    for name in (policy.small, policy.large):
        if name not in specs:
            raise ValueError(f"routing names unknown model '{name}'")
    return LocalModelsConfig(
        specs=specs, policy=policy,
        reserve_mb=int(raw.get("reserve_mb", 600)),
        idle_unload_s=float(raw.get("idle_unload_s", 600)),
        preload=str(raw.get("preload") or ""),
        max_failures=int(raw.get("max_failures", 3)),
        cooldown_s=float(raw.get("cooldown_s", 300)),
        history_turns=int(raw.get("history_turns", 6)),
        raw=raw,
    )


def resolve_runtime(name: str | None) -> type[ModelProvider]:
    """models.yaml `runtime:` -> provider class. "llama_cpp" (default) is built
    in; anything else is "package.module:ClassName" or "path/to/file.py:ClassName"
    (relative to the project root), and must subclass ModelProvider."""
    name = (name or "llama_cpp").strip()
    if name == "llama_cpp":
        from .llama_cpp import LlamaCppProvider
        return LlamaCppProvider
    from hal.embodiment import import_object
    cls = import_object(name, base_dir=_PROJECT_DIR)
    if not (isinstance(cls, type) and issubclass(cls, ModelProvider)):
        raise ValueError(f"runtime '{name}' is not a ModelProvider subclass")
    return cls


def build_manager(config: LocalModelsConfig, provider_cls: type[ModelProvider] | None = None,
                  **overrides) -> tuple[ModelManager, ModelSelector]:
    if provider_cls is None:
        provider_cls = resolve_runtime(config.raw.get("runtime"))
    manager = ModelManager(
        config.specs, provider_cls,
        reserve_mb=config.reserve_mb, idle_unload_s=config.idle_unload_s,
        max_failures=config.max_failures, cooldown_s=config.cooldown_s, **overrides,
    )
    return manager, ModelSelector(config.policy, config.specs)
