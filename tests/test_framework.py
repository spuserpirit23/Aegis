"""Framework readiness: central settings, validation, generated examples,
dependency manifests, logging, run-state commands, doctor and the CLI."""
import json
import logging
import os
import re
import threading
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from core import cli, doctor, runtime
from core import settings as S
from core.logging_setup import configure_logging

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ settings

def write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_precedence_env_then_dotenv_then_yaml_then_default(tmp_path):
    dotenv = write(tmp_path / ".env", "AEGIS_EMBODIMENT=rover\nAEGIS_LOG_LEVEL=DEBUG\n")
    yaml_file = write(tmp_path / "aegis.yaml", "embodiment: mobile\nlog_level: ERROR\n"
                                               "cloud_model: gemini-x\n")
    s = S.load(env={"AEGIS_LOG_LEVEL": "warning"}, dotenv=dotenv, yaml_path=yaml_file)
    assert (s["log_level"], s.sources["log_level"]) == ("WARNING", "env")
    assert (s["embodiment"], s.sources["embodiment"]) == ("rover", ".env")
    assert (s["cloud_model"], s.sources["cloud_model"]) == ("gemini-x", "aegis.yaml")
    assert (s["memory_path"], s.sources["memory_path"]) == ("memory.json", "default")
    assert s["local_models"] is True and not s.errors


def test_validation_reports_bad_values_unknown_keys_and_secrets_in_yaml(tmp_path):
    yaml_file = write(tmp_path / "aegis.yaml", "gemini_api_key: oops\nmystery: 1\n")
    s = S.load(env={"AEGIS_LOCAL_MODELS": "maybe", "AEGIS_EMOTION_PROVIDER": "psychic",
                    "AEGIS_EMBODIMENT": "teleporter"}, dotenv=None, yaml_path=yaml_file)
    messages = " | ".join(i.message for i in s.issues)
    assert "expected true/false" in messages
    assert "expected one of rule, local, cloud, auto" in messages
    assert "must not hold secrets" in messages
    assert "unknown setting 'mystery'" in messages
    assert "no embodiment profile 'teleporter'" in messages
    assert s["gemini_api_key"] is None                       # never read from yaml
    assert {i.key for i in s.errors} >= {"local_models", "emotion_provider", "gemini_api_key"}


def test_cloud_emotion_without_key_is_a_warning(tmp_path):
    s = S.load(env={"AEGIS_EMOTION_PROVIDER": "cloud"}, dotenv=None, yaml_path=None)
    assert any(i.level == "warning" and i.key == "emotion_provider" for i in s.issues)


def test_apply_exports_file_values_but_never_overrides_the_environment(tmp_path):
    dotenv = write(tmp_path / ".env", "AEGIS_EMBODIMENT=rover\nAEGIS_LOCAL_MODELS=no\n")
    environ = {"AEGIS_EMBODIMENT": "mobile"}
    s = S.load(env=environ, dotenv=dotenv, yaml_path=None)
    exported = S.apply(s, environ)
    assert environ == {"AEGIS_EMBODIMENT": "mobile", "AEGIS_LOCAL_MODELS": "0"}
    assert exported == ["AEGIS_LOCAL_MODELS"]


def test_public_view_masks_secrets():
    s = S.load(env={"GEMINI_API_KEY": "super-secret-value"}, dotenv=None, yaml_path=None)
    row = s.public()["gemini_api_key"]
    assert row["value"] == "set (18 characters)" and "super-secret" not in json.dumps(s.public())


def test_every_setting_the_code_reads_is_registered():
    """Any AEGIS_* variable read anywhere must be in the central registry."""
    found = set()
    for folder in ("brain", "core", "generation", "hal", "language", "plugins", "voice"):
        for path in (ROOT / folder).rglob("*.py"):
            found |= set(re.findall(r"\"(AEGIS_[A-Z_]+)\"", path.read_text(encoding="utf-8")))
    for path in (ROOT / "aegis_bridge.py", ROOT / "main.py"):
        found |= set(re.findall(r"\"(AEGIS_[A-Z_]+)\"", path.read_text(encoding="utf-8")))
    assert found - set(S.BY_ENV) == set()


def test_generated_examples_are_up_to_date():
    assert (ROOT / ".env.example").read_text(encoding="utf-8") == S.env_example(), \
        "run `aegis env-example --write`"
    assert (ROOT / "aegis.example.yaml").read_text(encoding="utf-8") == S.yaml_example(), \
        "run `aegis env-example --write --yaml`"
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for setting in S.SETTINGS:
        assert setting.env in text
    for name in ("SPOTIFY_REFRESH_TOKEN", "DISCORD_WEBHOOK_URL", "HOME_ASSISTANT_TOKEN"):
        assert f"\n{name}=" in text                          # plugin secrets listed


# ------------------------------------------------------------ dependency manifests

def _names(requirements: list[str]) -> set[str]:
    out = set()
    for line in requirements:
        line = line.split("#")[0].strip()
        if line and not line.startswith("-"):
            out.add(re.split(r"[<>=!\[ ;]", line, maxsplit=1)[0].lower().replace("_", "-"))
    return out


def test_pyproject_covers_every_requirements_file_and_package():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = _names(project["dependencies"])
    for extra in project["optional-dependencies"].values():
        declared |= _names(extra)
    for req in ROOT.glob("requirements*.txt"):
        missing = _names(req.read_text(encoding="utf-8").splitlines()) - declared
        assert not missing, f"{req.name} lists {missing} not in pyproject.toml"
    packages = set(tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
                   ["tool"]["setuptools"]["packages"])
    on_disk = {str(p.parent.relative_to(ROOT)).replace(os.sep, ".")
               for p in ROOT.glob("*/__init__.py") if p.parent.name not in ("tests",)}
    on_disk |= {str(p.parent.relative_to(ROOT)).replace(os.sep, ".")
                for p in ROOT.glob("*/*/__init__.py") if "tests" not in p.parts}
    assert on_disk - packages == set(), "add new packages to [tool.setuptools] packages"
    assert project["scripts"]["aegis"] == "core.cli:main"


# ------------------------------------------------------------ logging

def test_logging_writes_a_file_and_is_idempotent(tmp_path):
    target = tmp_path / "logs" / "aegis.log"
    try:
        configure_logging("DEBUG", target)
        configure_logging("INFO", target)                    # replaces, doesn't stack
        ours = [h for h in logging.getLogger().handlers if getattr(h, "_aegis_handler", False)]
        assert len(ours) == 2                                # console + file
        logging.getLogger("aegis.test").info("hello log")
        for h in ours:
            h.flush()
        assert "aegis.test: hello log" in target.read_text(encoding="utf-8")
    finally:
        configure_logging("INFO", None)


# ------------------------------------------------------------ run state

def test_pid_file_status_and_stale_cleanup(tmp_path):
    assert runtime.status()["running"] is False
    runtime.write_pid("rover", "cli")
    st = runtime.status()
    assert st["running"] is True and st["embodiment"] == "rover" and st["pid"] == os.getpid()
    runtime.clear_pid()
    assert runtime.read_pid() is None
    runtime.PID_FILE.write_text(json.dumps({"pid": 99999999, "ui": "cli"}), encoding="utf-8")
    assert runtime.status()["detail"].startswith("stale")
    assert runtime.stop() == (True, "was not running (removed stale pid file)")


def test_stop_asks_a_bridge_instance_to_shut_down(tmp_path, monkeypatch):
    from aegis_bridge import create_server
    from tests.fakes import offline_planner
    planner = offline_planner(str(tmp_path / "m.json"))
    token_file = tmp_path / "token"
    server = create_server(planner, port=0, token_file=token_file)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(runtime, "TOKEN_FILE", token_file)
        runtime.PID_FILE.write_text(json.dumps({"pid": os.getpid(), "ui": "bridge",
                                                "port": server.bridge.port}), encoding="utf-8")
        assert runtime.status()["bridge"]["status"] == "ready"
        ok, detail = runtime.stop(timeout_s=0.3)             # this process won't exit: that's fine
        assert server.bridge.shutdown_requested.is_set()
        assert not ok and "still running" in detail
        # Without the token, shutdown is refused.
        request = urllib.request.Request(f"http://127.0.0.1:{server.bridge.port}/shutdown",
                                         method="POST", data=b"{}")
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(request, timeout=3)
        assert err.value.code == 401
    finally:
        server.shutdown()
        server.server_close()


# ------------------------------------------------------------ doctor and CLI

def test_doctor_runs_every_section_and_masks_secrets(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "doctor-secret-123")
    monkeypatch.setenv("AEGIS_PLUGINS", "1")                 # conftest turns plugins off
    checks, s = doctor.run()
    names = {c.name for c in checks}
    assert {"python", "cloud model", "bridge port 8765", "disk"} <= names
    assert any(n.startswith("embodiment rover") for n in names)
    assert any(n.startswith("plugin robot") for n in names)
    assert not any(c.name == "doctor" for c in checks)       # no section crashed
    text = json.dumps(doctor.report(checks, s))
    assert "doctor-secret-123" not in text
    assert "[" in doctor.format_checks(checks)


def test_cli_commands(capsys):
    assert cli.main(["config", "--json"]) == 0
    assert "gemini_api_key" in json.loads(capsys.readouterr().out)["settings"]
    assert cli.main(["env-example"]) == 0
    assert "GEMINI_API_KEY=" in capsys.readouterr().out
    assert cli.main(["status"]) == 1                          # nothing running
    assert "not running" in capsys.readouterr().out
    assert cli.main(["embodiments"]) == 0
    assert "rover" in capsys.readouterr().out
    assert cli.main(["plugins"]) == 0
    assert "web_search" in capsys.readouterr().out


def test_start_refuses_an_invalid_configuration(monkeypatch, capsys):
    import main
    monkeypatch.setenv("AEGIS_LOG_LEVEL", "LOUD")
    assert main.main(["--embodiment", "rover", "--script", os.devnull]) == 2
    assert "Configuration error" in capsys.readouterr().out
    assert runtime.read_pid() is None
