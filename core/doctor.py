"""`aegis doctor`: check an installation and explain what is missing.

Each check returns OK, WARN or FAIL with a fix. FAIL means Aegis can't start
as configured; WARN means a feature will be unavailable (for example no
cloud key, or local model files not downloaded). Hardware probing
(microphone, speech output) only runs with --hardware because enumerating
audio devices is slow. The JSON report (--report) masks secrets and holds no
conversation data, so it can be attached to a bug report.
"""
from __future__ import annotations

import importlib.util
import json
import os
import platform
import shutil
import socket
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from . import settings as settings_mod
from .settings import PROJECT_DIR, Settings

OK, WARN, FAIL = "OK", "WARN", "FAIL"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


# Feature -> (import name, pip package, needed for)
PACKAGES = [
    ("yaml", "pyyaml", "everything", FAIL),
    ("requests", "requests", "weather and HTTP plugins", FAIL),
    ("google.genai", "google-genai", "starting the planner (cloud client)", FAIL),
    ("fasttext", "fasttext-wheel", "statistical language detection", WARN),
    ("speech_recognition", "SpeechRecognition", "microphone input", WARN),
    ("pyaudio", "PyAudio", "microphone input", WARN),
    ("pyttsx3", "pyttsx3", "speech output on Windows/macOS", WARN),
    ("llama_cpp", "llama-cpp-python (requirements-slm.txt)", "local models", WARN),
    ("psutil", "psutil (requirements-slm.txt)", "accurate free-RAM checks", WARN),
    ("pytest", "pytest", "running the tests", WARN),
]


def check_settings(s: Settings) -> list[Check]:
    checks = []
    for issue in s.issues:
        checks.append(Check(f"setting {issue.key}", FAIL if issue.level == "error" else WARN,
                            issue.message, "edit .env or aegis.yaml (see .env.example)"))
    if not s.issues:
        checks.append(Check("settings", OK, f"{len(settings_mod.SETTINGS)} settings valid"))
    if not s.get("gemini_api_key"):
        checks.append(Check("cloud model", WARN, "no GEMINI_API_KEY: cloud replies and tool use "
                            "(weather, plugins, robot motion) are unavailable",
                            "add GEMINI_API_KEY to .env"))
    else:
        checks.append(Check("cloud model", OK, f"key set; model {s.get('cloud_model')}"))
    return checks


def check_python() -> list[Check]:
    import aegis
    version = sys.version_info
    ok = version >= settings_mod.MIN_PYTHON
    checks = [Check("aegis", OK, f"{aegis.__version__} ({aegis.RELEASE_NAME}); APIs "
                    + ", ".join(f"{k} {v}" for k, v in aegis.API_VERSIONS.items()))]
    checks += [Check("python", OK if ok else FAIL, f"{platform.python_version()} on "
                    f"{platform.system()} {platform.machine()}",
                    "" if ok else "install Python 3.11")]
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    checks.append(Check("virtual environment", OK if in_venv else WARN,
                        sys.prefix if in_venv else "not running inside a virtual environment",
                        "" if in_venv else "run install.bat / install.sh, then use .venv"))
    for module, package, needed, severity in PACKAGES:
        present = _has(module)
        checks.append(Check(f"package {package.split()[0]}", OK if present else severity,
                            "installed" if present else f"missing: needed for {needed}",
                            "" if present else f"pip install {package.split()[0]}"))
    return checks


def check_models(s: Settings) -> list[Check]:
    if not s.get("local_models", True):
        return [Check("local models", OK, "disabled (AEGIS_LOCAL_MODELS=0)")]
    try:
        from generation.models import load_config
        cfg = load_config()
    except Exception as exc:
        return [Check("local models", FAIL, f"models config invalid: {exc}",
                      "fix generation/models.yaml or AEGIS_MODELS_CONFIG")]
    checks = []
    for name, spec in cfg.specs.items():
        path = Path(spec.path)
        if path.exists():
            checks.append(Check(f"model {name}", OK, f"{path.name}, {path.stat().st_size / 2**20:.0f} MB"))
        else:
            checks.append(Check(f"model {name}", WARN, f"file missing: {path}",
                                "python scripts/fetch_models.py"))
    return checks


def check_embodiments(s: Settings) -> list[Check]:
    from hal import available_profiles, load_embodiment
    checks = []
    for name in available_profiles():
        try:
            body = load_embodiment(name)            # constructed, never started here
            caps = ", ".join(sorted(body.capabilities())) or "none"
            active = name == str(s.get("embodiment"))
            checks.append(Check(f"embodiment {name}{' (selected)' if active else ''}", OK,
                                f"{'simulated; ' if body.simulated else ''}ui {body.ui}; {caps}"))
        except Exception as exc:
            checks.append(Check(f"embodiment {name}", FAIL, str(exc), f"fix embodiments/{name}.yaml"))
    return checks


def check_plugins(s: Settings) -> list[Check]:
    if not s.get("plugins", True):
        return [Check("plugins", OK, "plugin system disabled (AEGIS_PLUGINS=0)")]
    try:
        from plugins.registry import PluginRegistry, load_plugins_config
        cfg = load_plugins_config()
    except Exception as exc:
        return [Check("plugins config", FAIL, str(exc), "fix plugins/plugins.yaml")]
    registry = PluginRegistry(cfg)
    registry.discover()
    checks = []
    for name, record in sorted(registry.records.items()):
        if record.error:                             # rejected at load
            checks.append(Check(f"plugin {name}", FAIL, record.error))
            continue
        enabled = bool(cfg.entry(name).get("enabled"))
        missing = [k for k in record.cls.manifest.secrets if not os.environ.get(k)]
        if enabled and missing:
            checks.append(Check(f"plugin {name}", WARN, f"enabled but {', '.join(missing)} not set",
                                "add them to .env"))
        else:
            checks.append(Check(f"plugin {name}", OK, "enabled" if enabled else "available (disabled)"))
    return checks


def check_storage(s: Settings) -> list[Check]:
    checks = []
    memory = s.resolve_path("memory_path")
    if memory and memory.exists():
        try:
            data = json.loads(memory.read_text(encoding="utf-8"))
            users = len(data.get("users", {})) if isinstance(data, dict) else 0
            checks.append(Check("memory file", OK, f"{memory.name}: {users} profile(s)"))
        except (ValueError, OSError) as exc:
            checks.append(Check("memory file", FAIL, f"{memory} unreadable: {exc}",
                                "python -m brain.memory --help (repair tool)"))
    else:
        checks.append(Check("memory file", OK, "not created yet (made on first named user)"))
    for folder in (PROJECT_DIR / "logs", PROJECT_DIR / ".aegis"):
        try:
            folder.mkdir(exist_ok=True)
            probe = folder / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            checks.append(Check(f"folder {folder.name}/", OK, "writable"))
        except OSError as exc:
            checks.append(Check(f"folder {folder.name}/", FAIL, str(exc)))
    fasttext = s.resolve_path("fasttext_model")
    checks.append(Check("language model", OK if fasttext and fasttext.exists() else WARN,
                        fasttext.name if fasttext and fasttext.exists() else "lid.176.ftz missing: "
                        "language detection falls back to script and marker rules"))
    return checks


def check_runtime() -> list[Check]:
    from .runtime import status
    checks = []
    st = status()
    if st.get("running"):
        checks.append(Check("running instance", OK, f"pid {st['pid']} ({st.get('embodiment')}, "
                            f"{st.get('ui')})"))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        busy = sock.connect_ex(("127.0.0.1", 8765)) == 0
    if busy and not st.get("running"):
        checks.append(Check("bridge port 8765", WARN, "in use by another program",
                            "stop it, or that program will block the Aegis bridge"))
    else:
        checks.append(Check("bridge port 8765", OK, "in use by Aegis" if busy else "free"))
    total, _, free = shutil.disk_usage(PROJECT_DIR)
    checks.append(Check("disk", OK if free > 2 * 2**30 else WARN, f"{free / 2**30:.1f} GB free",
                        "" if free > 2 * 2**30 else "models need about 1.6 GB"))
    try:
        from generation.models.manager import available_ram_mb
        ram = available_ram_mb()
        if ram is not None:
            checks.append(Check("memory (RAM)", OK if ram > 1500 else WARN, f"{ram} MB available",
                                "" if ram > 1500 else "the 1.5B model needs ~1.3 GB plus headroom"))
    except Exception:
        pass
    return checks


def check_hardware(s: Settings) -> list[Check]:
    from hal import load_embodiment
    body = load_embodiment(str(s.get("embodiment")))
    problems = body.start()
    try:
        checks = [Check(f"device {slot}", OK if row["health"] == "ok" else WARN,
                        f"{row['name']}: {row['detail']}")
                  for slot, row in body.status()["devices"].items()]
        checks += [Check("device start", WARN, p) for p in problems]
        return checks or [Check("devices", OK, "this embodiment has no devices")]
    finally:
        body.stop()


def run(hardware: bool = False, s: Settings | None = None) -> tuple[list[Check], Settings]:
    s = s or settings_mod.load()
    settings_mod.apply(s)
    checks: list[Check] = []
    for section in (lambda: check_settings(s), check_python, lambda: check_models(s),
                    lambda: check_embodiments(s), lambda: check_plugins(s),
                    lambda: check_storage(s), check_runtime):
        try:
            checks += section()
        except Exception as exc:  # a broken check must not hide the others
            checks.append(Check("doctor", FAIL, f"check crashed: {type(exc).__name__}: {exc}"))
    if hardware:
        try:
            checks += check_hardware(s)
        except Exception as exc:
            checks.append(Check("hardware", FAIL, f"{type(exc).__name__}: {exc}"))
    return checks, s


def report(checks: list[Check], s: Settings) -> dict:
    return {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "aegis_version": __import__("aegis").__version__,
        "platform": {"python": platform.python_version(), "system": platform.system(),
                     "release": platform.release(), "machine": platform.machine()},
        "summary": {level: sum(c.status == level for c in checks) for level in (OK, WARN, FAIL)},
        "checks": [asdict(c) for c in checks],
        "settings": s.public(),
    }


def format_checks(checks: list[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = []
    for c in checks:
        lines.append(f"[{c.status:4}] {c.name.ljust(width)}  {c.detail}")
        if c.fix and c.status != OK:
            lines.append(f"       {' ' * width}  -> {c.fix}")
    counts = {level: sum(c.status == level for c in checks) for level in (OK, WARN, FAIL)}
    lines.append(f"\n{counts[OK]} ok, {counts[WARN]} warning(s), {counts[FAIL]} failure(s)")
    return "\n".join(lines)
