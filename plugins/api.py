"""Public plugin API, version 1 (see the "Aegis Core API" doc).

A plugin contributes skills. A skill is everything Aegis needs to offer one
action: the model-facing schema, the handler, who may run it, whether it
needs a spoken "yes" first, how to describe it in that question, and which
words route a turn to a tool-capable model. The registry
(plugins/registry.py) derives the tool list, the permission table and the
local-model routing markers from these specs, so a skill is defined once.

Plugins only ever see a PluginContext: their own settings, the secrets they
declared (read from the environment), a logger, an event publisher and a
clock. They get no access to the planner, memory or identity.
"""
from __future__ import annotations

import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar, Mapping, Sequence

from brain.identity import AuthStatus, coerce_status
from hal.interfaces import Health  # one Health type for devices, plugins and modules

API_VERSION = "1.0"

__all__ = [
    "API_VERSION", "Health", "Plugin", "PluginConfigError", "PluginContext", "PluginError",
    "PluginManifest", "SkillError", "SkillSpec", "fail", "ok",
]

_SKILL_NAME = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_PLUGIN_NAME = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
_CAPABILITY = re.compile(r"^[a-z]+(\.[a-z_]+)*$")
_VERSION = re.compile(r"^\d+\.\d+(\.\d+)?$")


class PluginError(Exception):
    """Base class for plugin problems the registry reports."""
    code = "plugin.error"


class PluginConfigError(PluginError):
    """Bad or missing settings/secrets. Raised from configure()."""
    code = "plugin.config_invalid"


class SkillError(PluginError):
    """An expected, user-level failure ("no active Spotify device"). The
    registry turns it into {"ok": False, "error": message} and, unlike any
    other exception, does not count it towards benching the plugin."""
    code = "skill.failed"


def ok(**fields: Any) -> dict:
    return {"ok": True, **fields}


def fail(error: str, **fields: Any) -> dict:
    return {"ok": False, "error": error, **fields}


@dataclass(frozen=True)
class SkillSpec:
    name: str
    description: str
    parameters: Mapping[str, Any]                 # JSON Schema "object"
    handler: Callable[..., Mapping[str, Any]]     # returns {"ok": bool, ...}
    min_status: AuthStatus = AuthStatus.CLAIMED
    requires_confirmation: bool = False
    describe: Callable[[Mapping[str, Any]], str] | None = None
    markers: tuple[str, ...] = ()
    capabilities: frozenset[str] = frozenset()
    timeout_s: float = 10.0

    def __post_init__(self) -> None:
        if not _SKILL_NAME.match(self.name):
            raise ValueError(f"skill name {self.name!r} must be snake_case, 2-48 characters")
        if not self.description.strip():
            raise ValueError(f"skill {self.name}: description is required")
        if (self.parameters or {}).get("type") != "object":
            raise ValueError(f"skill {self.name}: parameters must be a JSON Schema object")
        if not callable(self.handler):
            raise ValueError(f"skill {self.name}: handler must be callable")
        if not self.timeout_s > 0:
            raise ValueError(f"skill {self.name}: timeout_s must be positive")
        object.__setattr__(self, "min_status", coerce_status(self.min_status))
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        object.__setattr__(self, "markers", tuple(str(m).lower() for m in self.markers))
        for cap in self.capabilities:
            if not _CAPABILITY.match(cap):
                raise ValueError(f"skill {self.name}: bad capability {cap!r}")

    def tool_schema(self) -> dict:
        """The function declaration the cloud model sees."""
        return {"type": "function", "name": self.name, "description": self.description,
                "parameters": dict(self.parameters)}

    def describe_call(self, arguments: Mapping[str, Any]) -> str:
        """Short verb phrase for a confirmation question: 'pause Spotify'."""
        if self.describe is not None:
            try:
                text = str(self.describe(dict(arguments))).strip()
                if text:
                    return text
            except Exception:
                pass
        args = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
        return f"run {self.name}({args})"


@dataclass(frozen=True)
class PluginManifest:
    name: str
    version: str
    api_version: str
    description: str
    capabilities: frozenset[str] = frozenset()     # the most any skill may need
    config_defaults: Mapping[str, Any] = field(default_factory=dict)
    secrets: tuple[str, ...] = ()                  # env var NAMES, never values

    def __post_init__(self) -> None:
        if not _PLUGIN_NAME.match(self.name):
            raise ValueError(f"plugin name {self.name!r} must be snake_case, 2-32 characters")
        for value, label in ((self.version, "version"), (self.api_version, "api_version")):
            if not _VERSION.match(value):
                raise ValueError(f"plugin {self.name}: {label} {value!r} is not MAJOR.MINOR[.PATCH]")
        object.__setattr__(self, "capabilities", frozenset(self.capabilities))
        object.__setattr__(self, "secrets", tuple(self.secrets))
        for cap in self.capabilities:
            if not _CAPABILITY.match(cap):
                raise ValueError(f"plugin {self.name}: bad capability {cap!r}")


@dataclass
class PluginContext:
    plugin: str
    config: Mapping[str, Any]                      # config_defaults merged with plugins.yaml
    secrets: Mapping[str, str]                     # declared secrets that are set
    log: logging.Logger
    publish: Callable[[str, dict], None] = lambda topic, payload: None
    clock: Callable[[], float] = time.time
    # Hardware from the running embodiment, limited to the plugin's declared
    # capabilities: "motion", "expression", "switch:<name>", "sensor:<name>".
    devices: Mapping[str, Any] = field(default_factory=dict)

    def device(self, role: str) -> Any | None:
        return self.devices.get(role)

    def setting(self, key: str, default: Any = None) -> Any:
        return self.config.get(key, default)

    def secret(self, name: str, required: bool = True) -> str | None:
        value = self.secrets.get(name)
        if not value and required:
            raise PluginConfigError(f"{self.plugin}: environment variable {name} is not set")
        return value or None


class Plugin(ABC):
    """Lifecycle: configure(ctx) -> start() -> [skills run] -> stop()."""

    manifest: ClassVar[PluginManifest]

    def __init__(self) -> None:
        self.ctx: PluginContext | None = None

    def configure(self, ctx: PluginContext) -> None:
        """Validate settings and secrets; no network calls. Raise PluginConfigError."""
        self.ctx = ctx

    def start(self) -> None:
        """Acquire resources. Keep it fast; failures disable only this plugin."""

    def stop(self) -> None:
        """Release resources. Must not raise (the registry swallows it anyway)."""

    def health(self) -> Health:
        return Health("ok")

    def active_capabilities(self) -> frozenset[str]:
        """Capabilities this configuration actually needs (default: all
        declared). A calendar reading a local file needs no network."""
        return self.manifest.capabilities

    @abstractmethod
    def skills(self) -> Sequence[SkillSpec]:
        """Called after configure(); may depend on settings."""
