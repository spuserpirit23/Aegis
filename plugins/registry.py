"""Plugin discovery, configuration, lifecycle and failure isolation.

Discovery imports modules from plugins/builtin/ and, optionally, from the
folder named by AEGIS_PLUGINS_DIR; a module offers a plugin by defining
PLUGIN_CLASS. Nothing runs at discovery. A plugin starts only when
plugins/plugins.yaml enables it, its manifest and skills validate, and none
of the capabilities it needs are denied.

Isolation (plugins run in-process): every skill call runs on its own worker
thread with the skill's timeout. Exceptions, timeouts and malformed results
become {"ok": False, "error": ...}; after ``max_failures`` consecutive ones
the plugin is benched for ``cooldown_s``. Load, configure and start failures
disable only that plugin. A native crash inside a plugin is NOT contained.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import pkgutil
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

from brain import permission
from brain.identity import AuthStatus, coerce_status

from .api import API_VERSION, Plugin, PluginContext, PluginError, SkillError, SkillSpec

log = logging.getLogger("aegis.plugins")

_HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = _HERE / "plugins.yaml"
ENABLE_ENV = "AEGIS_PLUGINS"
CONFIG_ENV = "AEGIS_PLUGINS_CONFIG"
DIR_ENV = "AEGIS_PLUGINS_DIR"
BUILTIN_PACKAGE = "plugins.builtin"


class PluginState(str, Enum):
    DISCOVERED = "discovered"    # found, not enabled
    RUNNING = "running"
    DISABLED = "disabled"        # enabled, but a needed capability is denied
    FAILED = "failed"            # configure/start raised
    REJECTED = "rejected"        # invalid: import error, bad manifest, name clash...
    STOPPED = "stopped"


@dataclass
class PluginsConfig:
    enabled: bool = True
    offline: bool = False
    denied_capabilities: frozenset[str] = frozenset()
    max_failures: int = 3
    cooldown_s: float = 300.0
    plugins: dict[str, dict] = field(default_factory=dict)

    def entry(self, name: str) -> dict:
        return dict(self.plugins.get(name) or {})


def plugins_enabled(env: Mapping[str, str] = os.environ) -> bool:
    return env.get(ENABLE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def load_plugins_config(path: str | os.PathLike | None = None,
                        env: Mapping[str, str] = os.environ) -> PluginsConfig:
    path = Path(path or env.get(CONFIG_ENV) or DEFAULT_CONFIG)
    raw: dict = {}
    if path.exists():
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected a mapping")
    plugins = raw.get("plugins") or {}
    if not isinstance(plugins, dict):
        raise ValueError(f"{path}: 'plugins' must be a mapping")
    return PluginsConfig(
        enabled=bool(raw.get("enabled", True)) and plugins_enabled(env),
        offline=bool(raw.get("offline", False)),
        denied_capabilities=frozenset(str(c) for c in raw.get("denied_capabilities") or ()),
        max_failures=max(1, int(raw.get("max_failures", 3))),
        cooldown_s=max(0.0, float(raw.get("cooldown_s", 300))),
        plugins={str(k): dict(v or {}) for k, v in plugins.items()},
    )


@dataclass
class PluginRecord:
    name: str
    source: str
    cls: type[Plugin] | None = None
    factory: Callable[[], Plugin] | None = None
    state: PluginState = PluginState.DISCOVERED
    error: str | None = None
    plugin: Plugin | None = None
    skills: dict[str, SkillSpec] = field(default_factory=dict)
    policies: dict[str, tuple[AuthStatus, bool]] = field(default_factory=dict)
    calls: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    benched_until: float = 0.0
    last_error: str | None = None


def _api_compatible(declared: str) -> bool:
    try:
        major, minor = (int(p) for p in declared.split(".")[:2])
        core_major, core_minor = (int(p) for p in API_VERSION.split(".")[:2])
    except ValueError:
        return False
    return major == core_major and minor <= core_minor


def _run_with_timeout(fn: Callable[..., Any], kwargs: dict, timeout_s: float) -> Any:
    box: dict[str, Any] = {}

    def target():
        try:
            box["value"] = fn(**kwargs)
        except BaseException as exc:  # handed back to the caller's thread
            box["error"] = exc

    worker = threading.Thread(target=target, name="plugin-skill", daemon=True)
    worker.start()
    worker.join(timeout_s)
    if worker.is_alive():
        raise TimeoutError(f"no result within {timeout_s:g}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


_JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
               "array": list, "object": dict}


def _validate_arguments(spec: SkillSpec, arguments: Mapping[str, Any]) -> str | None:
    """Minimal JSON Schema check: required keys, primitive types, enums."""
    props = spec.parameters.get("properties") or {}
    for key in spec.parameters.get("required") or ():
        if arguments.get(key) in (None, ""):
            return f"missing required argument '{key}'"
    for key, value in arguments.items():
        schema = props.get(key)
        if schema is None:
            return f"unexpected argument '{key}'"
        expected = _JSON_TYPES.get(schema.get("type"))
        if expected is not None and value is not None:
            if isinstance(value, bool) and schema.get("type") in ("integer", "number"):
                return f"argument '{key}' must be a {schema['type']}"
            if not isinstance(value, expected):
                return f"argument '{key}' must be a {schema['type']}"
        if "enum" in schema and value not in schema["enum"]:
            return f"argument '{key}' must be one of {schema['enum']}"
    return None


class PluginRegistry:
    def __init__(self, config: PluginsConfig | None = None, *, event_bus=None,
                 env: Mapping[str, str] = os.environ, reserved_skills=(),
                 clock: Callable[[], float] = time.monotonic,
                 run_with_timeout: Callable[[Callable, dict, float], Any] = _run_with_timeout,
                 embodiment=None):
        self.config = config or PluginsConfig()
        self.event_bus = event_bus
        # With an embodiment, hardware capabilities (actuator.*, sensor.*,
        # voice.*) it doesn't provide are denied, and plugins get its devices.
        # Without one (tests, tools), plugins fall back to their own drivers.
        self.embodiment = embodiment
        self.env = env
        self.reserved_skills = frozenset(reserved_skills)
        self.clock = clock
        self._run = run_with_timeout
        self.records: dict[str, PluginRecord] = {}
        self._skill_owner: dict[str, str] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------ events

    def _publish(self, topic: str, **payload: Any) -> None:
        if self.event_bus is not None:
            self.event_bus.publish(topic, {"source": "plugins", **payload})

    # ------------------------------------------------------------ discovery

    def discover(self, package: str = BUILTIN_PACKAGE, extra_dir: str | None = None) -> list[str]:
        """Import candidate modules and record their plugins. Never raises."""
        found: list[str] = []
        try:
            pkg = importlib.import_module(package)
            for info in pkgutil.iter_modules(pkg.__path__):
                if not info.name.startswith("_"):
                    found += self._load_module(f"{package}.{info.name}", importlib.import_module)
        except Exception as exc:
            log.warning("plugin package %s could not be scanned: %s", package, exc)
        folder = extra_dir if extra_dir is not None else self.env.get(DIR_ENV)
        if folder:
            for path in sorted(Path(folder).glob("*.py")):
                if not path.name.startswith("_"):
                    found += self._load_module(str(path), self._import_file)
        return found

    @staticmethod
    def _import_file(path: str):
        name = f"aegis_user_plugin_{Path(path).stem}"
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    def _load_module(self, source: str, importer) -> list[str]:
        try:
            module = importer(source)
        except Exception as exc:
            key = Path(source).stem if source.endswith(".py") else source.rsplit(".", 1)[-1]
            self._reject(key, source, f"import failed: {type(exc).__name__}: {exc}")
            return []
        cls = getattr(module, "PLUGIN_CLASS", None)
        if cls is None:
            return []
        name = self.add(cls, source=source)
        return [name] if name else []

    def add(self, cls: type[Plugin], *, source: str = "manual",
            factory: Callable[[], Plugin] | None = None) -> str | None:
        """Register a plugin class (validated, not started). Returns its name."""
        manifest = getattr(cls, "manifest", None)
        name = getattr(manifest, "name", None) or getattr(cls, "__name__", "unknown")
        with self._lock:
            if not (isinstance(cls, type) and issubclass(cls, Plugin)):
                self._reject(name, source, "PLUGIN_CLASS is not a Plugin subclass")
                return None
            if manifest is None:
                self._reject(name, source, "plugin has no manifest")
                return None
            if name in self.records and self.records[name].state is not PluginState.REJECTED:
                self._reject(f"{name}@{source}", source, f"duplicate plugin name '{name}'")
                return None
            if not _api_compatible(manifest.api_version):
                self._reject(name, source, f"incompatible api_version {manifest.api_version} "
                                           f"(core supports {API_VERSION})")
                return None
            self.records[name] = PluginRecord(name, source, cls=cls, factory=factory)
            return name

    def _reject(self, name: str, source: str, error: str) -> None:
        log.warning("plugin %s rejected: %s", name, error)
        self.records[name] = PluginRecord(name, source, state=PluginState.REJECTED, error=error)
        self._publish("plugin.failed", plugin=name, error=error, stage="load")

    # ------------------------------------------------------------ lifecycle

    def start_all(self) -> list[str]:
        """Configure and start every enabled plugin. Returns the running names."""
        if not self.config.enabled:
            return []
        for name in list(self.records):
            record = self.records[name]
            if record.state is PluginState.DISCOVERED and self.config.entry(name).get("enabled"):
                self._start(record)
        return [n for n, r in self.records.items() if r.state is PluginState.RUNNING]

    def _start(self, record: PluginRecord) -> None:
        entry = self.config.entry(record.name)
        manifest = record.cls.manifest
        settings = {**dict(manifest.config_defaults), **dict(entry.get("settings") or {})}
        secrets = {k: self.env[k] for k in manifest.secrets if self.env.get(k)}
        ctx = PluginContext(
            plugin=record.name, config=settings, secrets=secrets,
            log=logging.getLogger(f"aegis.plugins.{record.name}"),
            publish=lambda topic, payload, _n=record.name: self._publish(
                f"plugin.{record.name}.{topic}", plugin=_n, **dict(payload)),
            clock=time.time,
            devices=(self.embodiment.devices_for(manifest.capabilities)
                     if self.embodiment is not None else {}),
        )
        stage = "create"
        try:
            plugin = record.factory() if record.factory else record.cls()
            stage = "configure"
            plugin.configure(ctx)
            needed = frozenset(plugin.active_capabilities())
            denied = self._denied() & needed
            if denied:
                record.state = PluginState.DISABLED
                record.error = f"capability denied: {', '.join(sorted(denied))}"
                return
            missing = self._missing_hardware(needed)
            if missing:
                record.state = PluginState.DISABLED
                record.error = (f"embodiment '{self.embodiment.name}' has no hardware for: "
                                f"{', '.join(sorted(missing))}")
                return
            stage = "skills"
            specs = list(plugin.skills())
            problem = self._check_skills(record.name, manifest.capabilities, specs)
            if problem:
                record.state = PluginState.REJECTED
                record.error = problem
                self._publish("plugin.failed", plugin=record.name, error=problem, stage=stage)
                return
            stage = "start"
            plugin.start()
        except Exception as exc:
            record.state = PluginState.FAILED
            record.error = f"{stage} failed: {type(exc).__name__}: {exc}"
            log.warning("plugin %s %s", record.name, record.error)
            self._publish("plugin.failed", plugin=record.name, error=record.error, stage=stage)
            return

        overrides = entry.get("overrides") or {}
        with self._lock:
            for spec in specs:
                min_status, confirm = self._tightened(spec, overrides.get(spec.name) or {})
                permission.register_skill(spec.name, min_status, confirm)
                record.skills[spec.name] = spec
                record.policies[spec.name] = (min_status, confirm)
                self._skill_owner[spec.name] = record.name
            record.plugin = plugin
            record.state = PluginState.RUNNING
            record.error = None
        self._publish("plugin.started", plugin=record.name, skills=sorted(record.skills))

    def _denied(self) -> frozenset[str]:
        denied = set(self.config.denied_capabilities)
        if self.config.offline:
            denied.add("network")
        return frozenset(denied)

    def _missing_hardware(self, needed: frozenset[str]) -> frozenset[str]:
        if self.embodiment is None:
            return frozenset()
        hardware = {c for c in needed if c.startswith(("actuator.", "sensor.", "voice."))}
        return frozenset(hardware - set(self.embodiment.capabilities()))

    def _check_skills(self, plugin: str, declared: frozenset[str], specs: list) -> str | None:
        names: set[str] = set()
        for spec in specs:
            if not isinstance(spec, SkillSpec):
                return "skills() must return SkillSpec objects"
            if spec.name in names:
                return f"skill '{spec.name}' is defined twice"
            if spec.name in self.reserved_skills:
                return f"skill '{spec.name}' clashes with a built-in skill"
            owner = self._skill_owner.get(spec.name)
            if owner and owner != plugin:
                return f"skill '{spec.name}' is already provided by plugin '{owner}'"
            undeclared = spec.capabilities - declared
            if undeclared:
                return (f"skill '{spec.name}' uses undeclared capabilities: "
                        f"{', '.join(sorted(undeclared))}")
            names.add(spec.name)
        return None

    @staticmethod
    def _tightened(spec: SkillSpec, override: Mapping[str, Any]) -> tuple[AuthStatus, bool]:
        """Config may raise a skill's tier or add confirmation, never loosen."""
        min_status = spec.min_status
        if override.get("min_status"):
            wanted = coerce_status(override["min_status"])
            if wanted.rank > min_status.rank:
                min_status = wanted
        confirm = spec.requires_confirmation or bool(override.get("requires_confirmation"))
        return min_status, confirm

    def stop_all(self) -> None:
        for name in reversed(list(self.records)):
            record = self.records[name]
            if record.state is not PluginState.RUNNING:
                continue
            try:
                record.plugin.stop()
            except Exception as exc:
                log.warning("plugin %s stop failed: %s", name, exc)
            with self._lock:
                for skill in record.skills:
                    permission.unregister_skill(skill)
                    self._skill_owner.pop(skill, None)
                record.skills.clear()
                record.state = PluginState.STOPPED
            self._publish("plugin.stopped", plugin=name)

    # ------------------------------------------------------------ skills

    def skills(self) -> dict[str, SkillSpec]:
        return {skill: self.records[owner].skills[skill]
                for skill, owner in self._skill_owner.items()}

    def tool_schemas(self) -> list[dict]:
        return [spec.tool_schema() for spec in self.skills().values()]

    def markers(self) -> tuple[str, ...]:
        seen: list[str] = []
        for spec in self.skills().values():
            seen += [m for m in spec.markers if m not in seen]
        return tuple(seen)

    def describe(self, skill: str, arguments: Mapping[str, Any]) -> str | None:
        spec = self.skills().get(skill)
        return spec.describe_call(arguments) if spec else None

    def handlers(self) -> dict[str, Callable[..., dict]]:
        """Skill name -> callable(**arguments) running through invoke()."""
        return {name: (lambda _n=name, **kw: self.invoke(_n, kw)) for name in self.skills()}

    def invoke(self, skill: str, arguments: Mapping[str, Any] | None = None) -> dict:
        """Run a skill with isolation. Always returns {"ok": bool, ...}.
        Permission is checked by the caller (the planner), at the point of use."""
        arguments = dict(arguments or {})
        owner = self._skill_owner.get(skill)
        if owner is None:
            return {"ok": False, "error": f"unknown skill '{skill}'"}
        record = self.records[owner]
        if record.state is not PluginState.RUNNING:
            return {"ok": False, "error": f"plugin '{owner}' is not running"}
        now = self.clock()
        if now < record.benched_until:
            wait = int(record.benched_until - now) + 1
            return {"ok": False, "error": f"plugin '{owner}' is paused after repeated "
                                          f"failures; try again in {wait}s"}
        spec = record.skills[skill]
        problem = _validate_arguments(spec, arguments)
        if problem:
            return {"ok": False, "error": problem}

        record.calls += 1
        try:
            result = self._run(spec.handler, arguments, spec.timeout_s)
        except SkillError as exc:
            return {"ok": False, "error": str(exc)}
        except TimeoutError as exc:
            return self._failure(record, skill, "timeout", f"{skill} timed out: {exc}")
        except Exception as exc:
            return self._failure(record, skill, "exception", f"{type(exc).__name__}: {exc}")
        if not isinstance(result, Mapping) or "ok" not in result:
            return self._failure(record, skill, "bad_result",
                                 f"{skill} returned {type(result).__name__}, not a result dict")
        record.consecutive_failures = 0
        return dict(result)

    def _failure(self, record: PluginRecord, skill: str, kind: str, error: str) -> dict:
        record.failures += 1
        record.consecutive_failures += 1
        record.last_error = error
        log.warning("plugin %s skill %s failed (%s): %s", record.name, skill, kind, error)
        self._publish("plugin.skill_failed", plugin=record.name, skill=skill, error_kind=kind)
        if record.consecutive_failures >= self.config.max_failures:
            record.benched_until = self.clock() + self.config.cooldown_s
            record.consecutive_failures = 0
            self._publish("plugin.benched", plugin=record.name, error=error,
                          until=record.benched_until)
        return {"ok": False, "error": f"{skill} failed: {error}"}

    # ------------------------------------------------------------ status

    def status(self) -> dict:
        now = self.clock()
        plugins = {}
        for name, record in self.records.items():
            health = None
            if record.state is PluginState.RUNNING:
                try:
                    h = record.plugin.health()
                    health = {"status": h.status, "detail": h.detail}
                except Exception as exc:
                    health = {"status": "failed", "detail": f"health() raised {exc}"}
            manifest = getattr(record.cls, "manifest", None)
            plugins[name] = {
                "state": record.state.value,
                "error": record.error,
                "source": record.source,
                "version": getattr(manifest, "version", None),
                "capabilities": sorted(getattr(manifest, "capabilities", ()) or ()),
                "enabled_in_config": bool(self.config.entry(name).get("enabled")),
                "skills": {s: {"min_status": p[0].value, "requires_confirmation": p[1]}
                           for s, p in record.policies.items() if s in record.skills},
                "calls": record.calls,
                "failures": record.failures,
                "benched_for_s": max(0, round(record.benched_until - now)) or None,
                "last_error": record.last_error,
                "health": health,
            }
        return {"enabled": self.config.enabled, "offline": self.config.offline,
                "denied_capabilities": sorted(self._denied()), "plugins": plugins}


def merge_profile_plugins(config: PluginsConfig, overrides: Mapping[str, Mapping]) -> None:
    """Apply an embodiment profile's plugin entries on top of plugins.yaml:
    keys replace, except `settings` and `overrides`, which merge per key."""
    for name, entry in (overrides or {}).items():
        merged = config.entry(name)
        for key, value in dict(entry or {}).items():
            if key in ("settings", "overrides") and isinstance(value, Mapping):
                merged[key] = {**dict(merged.get(key) or {}), **dict(value)}
            else:
                merged[key] = value
        config.plugins[name] = merged


def build_registry(*, event_bus=None, reserved_skills=(), env: Mapping[str, str] = os.environ,
                   config_path: str | None = None, embodiment=None) -> PluginRegistry:
    """Load plugins.yaml, discover plugins and start the enabled ones.
    Never raises: a bad config leaves plugins off and says why."""
    try:
        config = load_plugins_config(config_path, env)
    except (OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        log.warning("plugins disabled: bad config (%s)", exc)
        config = PluginsConfig(enabled=False)
    if embodiment is not None:
        merge_profile_plugins(config, embodiment.plugins)
    registry = PluginRegistry(config, event_bus=event_bus, env=env,
                              reserved_skills=reserved_skills, embodiment=embodiment)
    if config.enabled:
        registry.discover()
        running = registry.start_all()
        if running:
            print(f"[plugins] running: {', '.join(running)}")
    return registry
