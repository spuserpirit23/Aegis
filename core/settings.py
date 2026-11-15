"""Central settings: every option Aegis reads, in one validated registry.

Sources, highest priority first:

    1. the process environment          (AEGIS_EMBODIMENT=rover python main.py)
    2. .env in the project root         (secrets and per-machine values)
    3. aegis.yaml in the project root   (shared, non-secret project settings)
    4. the defaults below

Modules keep reading their own environment variables and per-module YAML
files (generation/models.yaml, mind/emotion.yaml, plugins/plugins.yaml,
embodiments/*.yaml); apply() exports values from .env and aegis.yaml into
the environment once at startup, so one place configures everything
without rewriting any module's loader. Secrets are refused in aegis.yaml.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

PROJECT_DIR = Path(__file__).resolve().parent.parent
DOTENV_PATH = PROJECT_DIR / ".env"
YAML_PATH = PROJECT_DIR / "aegis.yaml"
MIN_PYTHON = (3, 10)

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


@dataclass(frozen=True)
class Setting:
    key: str                       # aegis.yaml key
    env: str                       # environment variable
    section: str
    description: str
    default: Any = None
    kind: str = "str"              # str | bool | int | choice | path | secret | csv
    choices: tuple[str, ...] = ()
    must_exist: bool = False       # path settings: warn when the path is missing


SETTINGS: tuple[Setting, ...] = (
    # cloud model ---------------------------------------------------
    Setting("gemini_api_key", "GEMINI_API_KEY", "cloud",
            "Gemini API key. Empty = no cloud model: local models and offline replies answer.",
            kind="secret"),
    Setting("cloud_model", "AEGIS_MODEL", "cloud", "Cloud model id.", "gemini-3.6-flash"),
    # body ----------------------------------------------------------
    Setting("embodiment", "AEGIS_EMBODIMENT", "hardware",
            "Embodiment profile: a name in embodiments/ or a .yaml path.", "desktop"),
    # local models --------------------------------------------------
    Setting("local_models", "AEGIS_LOCAL_MODELS", "models",
            "Use local GGUF models (Qwen2.5 0.5B/1.5B via llama.cpp).", True, kind="bool"),
    Setting("models_dir", "AEGIS_MODELS_DIR", "models",
            "Folder holding the GGUF files (default: models/).", kind="path"),
    Setting("models_config", "AEGIS_MODELS_CONFIG", "models",
            "Local model config (default: generation/models.yaml).", kind="path", must_exist=True),
    # language ------------------------------------------------------
    Setting("fasttext_model", "FASTTEXT_LID_MODEL", "language",
            "fasttext language-ID model file.", "lid.176.ftz", kind="path", must_exist=True),
    Setting("stt_language", "AEGIS_STT_LANGUAGE", "voice",
            "Force the speech-recognition locale, e.g. hi-IN (default: follow the conversation)."),
    # emotion -------------------------------------------------------
    Setting("emotion_provider", "AEGIS_EMOTION_PROVIDER", "emotion",
            "Emotion analysis: rule (no model), local (transformers), cloud (Gemini), auto.",
            kind="choice", choices=("rule", "local", "cloud", "auto")),
    Setting("emotion_config", "AEGIS_EMOTION_CONFIG", "emotion",
            "Emotion engine config (default: mind/emotion.yaml).", kind="path", must_exist=True),
    Setting("emotion_cloud_model", "AEGIS_EMOTION_CLOUD_MODEL", "emotion",
            "Cloud model for emotion analysis."),
    Setting("emotion_local_model", "AEGIS_EMOTION_LOCAL_MODEL", "emotion",
            "Hugging Face model for local emotion analysis."),
    # plugins -------------------------------------------------------
    Setting("plugins", "AEGIS_PLUGINS", "plugins", "Enable the plugin system.", True, kind="bool"),
    Setting("plugins_config", "AEGIS_PLUGINS_CONFIG", "plugins",
            "Plugin config (default: plugins/plugins.yaml).", kind="path", must_exist=True),
    Setting("plugins_dir", "AEGIS_PLUGINS_DIR", "plugins",
            "Extra folder of your own plugins (*.py defining PLUGIN_CLASS).", kind="path",
            must_exist=True),
    # storage, bridge, logs ----------------------------------------
    Setting("memory_path", "AEGIS_MEMORY_PATH", "storage",
            "Conversation memory file (relative to the project root).", "memory.json", kind="path"),
    Setting("bridge_token", "AEGIS_BRIDGE_TOKEN", "bridge",
            "Fixed bridge token. Leave empty: a fresh one is minted every launch.", kind="secret"),
    Setting("bridge_allowed_origins", "AEGIS_BRIDGE_ALLOWED_ORIGINS", "bridge",
            "Browser origins allowed to call the bridge, comma-separated.", kind="csv"),
    Setting("audit_log", "AEGIS_AUDIT_LOG", "logging",
            "Security audit log (default: logs/audit.jsonl).", kind="path"),
    Setting("log_level", "AEGIS_LOG_LEVEL", "logging", "Log file level.", "INFO",
            kind="choice", choices=("DEBUG", "INFO", "WARNING", "ERROR")),
    Setting("log_file", "AEGIS_LOG_FILE", "logging",
            "Application log (default: logs/aegis.log; 'off' disables it).", "logs/aegis.log",
            kind="path"),
)

BY_KEY = {s.key: s for s in SETTINGS}
BY_ENV = {s.env: s for s in SETTINGS}


@dataclass(frozen=True)
class Issue:
    level: str                     # "error" | "warning"
    key: str
    message: str


@dataclass
class Settings:
    values: dict[str, Any]
    sources: dict[str, str]        # key -> "env" | ".env" | "aegis.yaml" | "default"
    issues: list[Issue] = field(default_factory=list)

    def __getitem__(self, key: str) -> Any:
        return self.values[key]

    def get(self, key: str, default: Any = None) -> Any:
        value = self.values.get(key)
        return default if value in (None, "") else value

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.level == "error"]

    def resolve_path(self, key: str) -> Path | None:
        value = self.get(key)
        if not value:
            return None
        path = Path(str(value)).expanduser()
        return path if path.is_absolute() else PROJECT_DIR / path

    def public(self) -> dict[str, dict]:
        """Values with secrets masked, for `aegis config` and diagnostic reports."""
        out = {}
        for s in SETTINGS:
            value = self.values.get(s.key)
            if s.kind == "secret" and value:
                value = f"set ({len(str(value))} characters)"
            out[s.key] = {"value": value, "source": self.sources[s.key], "env": s.env,
                          "section": s.section}
        return out


# ------------------------------------------------------------------ loading

_USE_DEFAULT = object()   # resolve DOTENV_PATH / YAML_PATH at call time (tests patch them)


def read_dotenv(path: Path | None = None) -> dict[str, str]:
    """KEY=VALUE lines; '#' comments; optional quotes. Same rules as the
    planner's loader, which it replaces at startup."""
    path = path or DOTENV_PATH
    if not path.exists():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip().removeprefix("export ").strip(), value.strip().strip("\"'")
        if key and value:
            values[key] = value
    return values


def read_yaml(path: Path | None = None) -> dict[str, Any]:
    path = path or YAML_PATH
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected a mapping of setting: value")
    return data


def _convert(setting: Setting, raw: Any) -> tuple[Any, str | None]:
    if raw is None or raw == "":
        return None, None
    if setting.kind == "bool":
        if isinstance(raw, bool):
            return raw, None
        text = str(raw).strip().lower()
        if text in _TRUE:
            return True, None
        if text in _FALSE:
            return False, None
        return None, f"expected true/false, got {raw!r}"
    if setting.kind == "int":
        try:
            return int(raw), None
        except (TypeError, ValueError):
            return None, f"expected a whole number, got {raw!r}"
    if setting.kind == "choice":
        text = str(raw).strip()
        match = next((c for c in setting.choices if c.lower() == text.lower()), None)
        if match is None:
            return None, f"expected one of {', '.join(setting.choices)}, got {raw!r}"
        return match, None
    if setting.kind == "csv":
        items = raw if isinstance(raw, list) else str(raw).split(",")
        return ",".join(str(i).strip() for i in items if str(i).strip()), None
    return str(raw), None


def load(env: Mapping[str, str] | None = None, dotenv: Any = _USE_DEFAULT,
         yaml_path: Any = _USE_DEFAULT) -> Settings:
    """``dotenv`` / ``yaml_path``: a path, None to skip that source, or the default file."""
    env = os.environ if env is None else env
    dotenv = DOTENV_PATH if dotenv is _USE_DEFAULT else dotenv
    yaml_path = YAML_PATH if yaml_path is _USE_DEFAULT else yaml_path
    issues: list[Issue] = []
    dotenv_values = read_dotenv(dotenv) if dotenv else {}
    try:
        file_values = read_yaml(yaml_path) if yaml_path else {}
    except (ValueError, yaml.YAMLError) as exc:
        issues.append(Issue("error", "aegis.yaml", str(exc)))
        file_values = {}

    for key in file_values:
        if key not in BY_KEY:
            issues.append(Issue("warning", key, f"aegis.yaml: unknown setting '{key}' (ignored)"))
        elif BY_KEY[key].kind == "secret" and file_values[key]:
            issues.append(Issue("error", key, f"aegis.yaml must not hold secrets; put "
                                              f"{BY_KEY[key].env} in .env instead"))

    values, sources = {}, {}
    for s in SETTINGS:
        for source, raw in (("env", env.get(s.env)), (".env", dotenv_values.get(s.env)),
                            ("aegis.yaml", None if s.kind == "secret" else file_values.get(s.key)),
                            ("default", s.default)):
            if raw is None or raw == "":
                continue
            value, problem = _convert(s, raw)
            if problem:
                issues.append(Issue("error", s.key, f"{s.env} ({source}): {problem}"))
                continue
            values[s.key], sources[s.key] = value, source
            break
        else:
            values[s.key], sources[s.key] = None, "default"
    settings = Settings(values, sources, issues)
    settings.issues.extend(validate(settings))
    return settings


# ------------------------------------------------------------------ validation

def validate(settings: Settings) -> list[Issue]:
    """Cross-checks that don't need optional packages or hardware."""
    issues: list[Issue] = []
    if sys.version_info < MIN_PYTHON:
        issues.append(Issue("error", "python", f"Python {sys.version.split()[0]} is too old; "
                                               f"Aegis needs {'.'.join(map(str, MIN_PYTHON))}+"))
    for s in SETTINGS:
        if s.kind == "path" and s.must_exist and settings.get(s.key):
            path = settings.resolve_path(s.key)
            if path is not None and not path.exists():
                issues.append(Issue("warning", s.key, f"{s.env}: {path} does not exist"))
    provider = settings.get("emotion_provider")
    if provider in ("cloud", "auto") and not settings.get("gemini_api_key"):
        issues.append(Issue("warning", "emotion_provider",
                            f"emotion provider '{provider}' needs GEMINI_API_KEY; rules will be used"))
    embodiment = str(settings.get("embodiment", "desktop"))
    if not embodiment.endswith((".yaml", ".yml")):
        if not (PROJECT_DIR / "embodiments" / f"{embodiment}.yaml").exists():
            issues.append(Issue("error", "embodiment", f"no embodiment profile '{embodiment}'"))
    elif not settings.resolve_path("embodiment").exists():
        issues.append(Issue("error", "embodiment", f"embodiment file {embodiment} does not exist"))
    return issues


# ------------------------------------------------------------------ apply

def apply(settings: Settings, environ: dict | None = None) -> list[str]:
    """Export values from .env/aegis.yaml into the environment for modules
    that read their variables directly. Never overrides the real environment.
    Returns the variables set."""
    environ = os.environ if environ is None else environ
    exported = []
    for s in SETTINGS:
        if settings.sources[s.key] not in (".env", "aegis.yaml"):
            continue
        value = settings.values[s.key]
        if value is None or s.env in environ:
            continue
        environ[s.env] = ("1" if value else "0") if s.kind == "bool" else str(value)
        exported.append(s.env)
    # .env may also carry plugin secrets (SPOTIFY_*, ...) that aren't core settings.
    for key, value in read_dotenv().items() if environ is os.environ else ():
        if key not in BY_ENV and key not in environ:
            environ[key] = value
            exported.append(key)
    return exported


# ------------------------------------------------------------------ .env.example

def plugin_secrets() -> dict[str, list[str]]:
    """Secret env var names each discoverable plugin declares (no imports run
    beyond the plugin modules themselves)."""
    try:
        from plugins.registry import PluginRegistry, PluginsConfig
        registry = PluginRegistry(PluginsConfig(enabled=False), env={})
        registry.discover()
    except Exception:
        return {}
    return {name: list(rec.cls.manifest.secrets) for name, rec in sorted(registry.records.items())
            if rec.cls is not None and rec.cls.manifest.secrets}


def env_example(extra_secrets: Mapping[str, list[str]] | None = None) -> str:
    extra_secrets = plugin_secrets() if extra_secrets is None else extra_secrets
    lines = ["# Aegis environment settings. Copy to .env and fill in what you need;",
             "# every line is optional. Generated by `aegis env-example` from",
             "# core/settings.py: regenerate it after adding a setting.",
             "# Non-secret settings can also live in aegis.yaml (see aegis.example.yaml).", ""]
    section = None
    for s in SETTINGS:
        if s.section != section:
            section = s.section
            lines += ["", f"# ---- {section} " + "-" * max(0, 60 - len(section))]
        lines.append(f"# {s.description}")
        if s.choices:
            lines.append(f"#   one of: {', '.join(s.choices)}")
        default = s.default
        if isinstance(default, bool):
            default = "1" if default else "0"
        lines.append(f"{s.env}=" if s.kind == "secret" or default is None else f"# {s.env}={default}")
    if extra_secrets:
        lines += ["", "# ---- plugin secrets (only for plugins you enable in plugins/plugins.yaml)"]
        for plugin, names in extra_secrets.items():
            lines.append(f"# {plugin}")
            lines += [f"{n}=" for n in names]
    return "\n".join(lines) + "\n"


def markdown_table() -> str:
    """The settings table in docs/configuration.md (kept in sync by a test)."""
    rows = ["| Setting (`aegis.yaml`) | Environment variable | Default | Description |",
            "|---|---|---|---|"]
    for s in SETTINGS:
        default = s.default
        if isinstance(default, bool):
            default = "true" if default else "false"
        key = f"`{s.key}`" if s.kind != "secret" else f"`{s.key}` (secret: `.env` only)"
        extra = f" One of: {', '.join(s.choices)}." if s.choices else ""
        rows.append(f"| {key} | `{s.env}` | {f'`{default}`' if default is not None else '—'} "
                    f"| {s.description}{extra} |")
    return "\n".join(rows)


def yaml_example() -> str:
    lines = ["# Aegis project settings (non-secret). Copy to aegis.yaml to use it.",
             "# Environment variables and .env override anything here.", ""]
    for s in SETTINGS:
        if s.kind == "secret":
            continue
        default = s.default
        if isinstance(default, bool):
            default = "true" if default else "false"
        lines.append(f"# {s.key}: {default if default is not None else ''}".rstrip()
                     + f"      # {s.description}")
    return "\n".join(lines) + "\n"
