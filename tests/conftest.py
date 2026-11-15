import pytest

from brain.audit import AuditLog, set_audit_log


@pytest.fixture(autouse=True)
def isolated_audit_log(tmp_path):
    """Keep tests from writing to the real logs/audit.jsonl."""
    log = AuditLog(tmp_path / "audit.jsonl")
    set_audit_log(log)
    yield log
    set_audit_log(None)


@pytest.fixture(autouse=True)
def no_audio_hardware(monkeypatch):
    """Bridges probe the microphone in a background thread; keep tests off
    the real audio stack (PortAudio), which is slow and machine-dependent."""
    monkeypatch.setattr("aegis_bridge.microphone_status",
                        lambda: "microphone ready: 1 device(s); default input will be used")


@pytest.fixture(autouse=True)
def no_plugins(monkeypatch):
    """Planners built in tests never load plugins from the real plugins.yaml.
    Plugin tests build their own PluginRegistry explicitly."""
    monkeypatch.setenv("AEGIS_PLUGINS", "0")


@pytest.fixture(autouse=True)
def no_local_models(monkeypatch):
    """Never load real GGUF weights in tests, even when models/ holds them.
    Tests that exercise the local backend inject a fake provider explicitly."""
    monkeypatch.setenv("AEGIS_LOCAL_MODELS", "0")


@pytest.fixture(autouse=True)
def no_legacy_emotion_classifier(monkeypatch):
    """brain/emotion.py loads a Hugging Face transformers model on first use
    when transformers is installed: minutes of loading (or a network fetch)
    that made the suite slow and intermittently fail. Its tests check the
    keyword rules, which run without the model."""
    monkeypatch.setattr("brain.emotion._emotion_classifier", False)


@pytest.fixture(autouse=True)
def isolated_runtime_files(tmp_path, monkeypatch):
    """Keep tests away from the real .aegis/aegis.pid and logs/aegis.log, and
    from settings in the developer's real .env / aegis.yaml."""
    from core import runtime, settings
    monkeypatch.setattr(runtime, "PID_FILE", tmp_path / "aegis.pid")
    monkeypatch.setattr(settings, "DOTENV_PATH", tmp_path / "no.env")
    monkeypatch.setattr(settings, "YAML_PATH", tmp_path / "no-aegis.yaml")
    monkeypatch.setenv("AEGIS_LOG_FILE", "off")
