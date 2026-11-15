"""The example projects in examples/ must keep working: each is exercised the
way its README tells a developer to use it (no network, no hardware)."""
import os
from pathlib import Path

import pytest

from brain import permission
from brain.identity import AuthStatus
from hal import build_embodiment, load_embodiment
from plugins import PluginRegistry, PluginsConfig, PluginState
from plugins.registry import load_plugins_config, merge_profile_plugins

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"


@pytest.fixture(autouse=True)
def clean_permissions():
    before = dict(permission.SKILL_MIN_STATUS)
    yield
    for name in list(permission.SKILL_MIN_STATUS):
        if name not in before:
            permission.unregister_skill(name)


# ------------------------------------------------------------ hello_plugin

def dice_registry(seed=7):
    cfg = load_plugins_config(EXAMPLES / "hello_plugin" / "plugins.yaml", env={})
    cfg.plugins["dice"]["settings"]["seed"] = seed
    reg = PluginRegistry(cfg, env={})
    reg.discover(extra_dir=str(EXAMPLES / "hello_plugin"))
    reg.start_all()
    return reg


def test_hello_plugin_rolls_dice_for_anyone():
    reg = dice_registry()
    assert reg.records["dice"].state is PluginState.RUNNING
    assert permission.check_permission("roll_dice", AuthStatus.GUEST).allowed
    first = reg.invoke("roll_dice", {"sides": 6, "count": 3})
    assert first["ok"] and len(first["rolls"]) == 3 and first["total"] == sum(first["rolls"])
    assert dice_registry().invoke("roll_dice", {"sides": 6, "count": 3}) == first  # seeded
    assert reg.invoke("flip_coin", {})["result"] in ("heads", "tails")
    assert reg.invoke("roll_dice", {"count": 7}) == {"ok": False,
                                                     "error": "I can roll between 1 and 6 dice"}
    assert "dice" in reg.markers()


# ------------------------------------------------------------ custom_hardware

def test_custom_sensor_loads_from_the_profile_and_reads(tmp_path):
    body = load_embodiment(str(EXAMPLES / "custom_hardware" / "pi_desk.yaml"))
    assert type(body.sensors["cpu"]).__name__ == "CpuTemperatureSensor"
    assert body.capabilities() == {"sensor.temperature", "voice.output"}
    thermal = tmp_path / "temp"
    thermal.write_text("48500\n")                       # millidegrees, like /sys thermal zones
    body.sensors["cpu"].path = str(thermal)
    assert body.sensors["cpu"].read().value == 48.5


def test_custom_sensor_reports_unavailable_instead_of_guessing(tmp_path, monkeypatch):
    from hal.embodiment import import_object   # examples aren't a package: load by path
    CpuTemperatureSensor = import_object(
        f"{EXAMPLES / 'custom_hardware' / 'cpu_temperature.py'}:CpuTemperatureSensor")
    monkeypatch.setitem(__import__("sys").modules, "psutil", None)   # no psutil source either
    sensor = CpuTemperatureSensor("cpu", {"path": str(tmp_path / "missing")})
    reading = sensor.read()
    assert reading.ok is False and reading.value is None and "no CPU temperature" in reading.error
    assert sensor.health().status == "unavailable"


def hardware_registry(body):
    cfg = PluginsConfig()
    merge_profile_plugins(cfg, body.plugins)
    merge_profile_plugins(cfg, {"desk_sensors": {"enabled": True}})
    reg = PluginRegistry(cfg, env={}, embodiment=body)
    reg.discover(extra_dir=str(EXAMPLES / "custom_hardware" / "plugins"))
    reg.start_all()
    return reg


def test_hardware_plugin_reads_the_custom_sensor(tmp_path):
    body = load_embodiment(str(EXAMPLES / "custom_hardware" / "pi_desk.yaml"))
    thermal = tmp_path / "temp"
    thermal.write_text("51.25")
    body.sensors["cpu"].path = str(thermal)
    body.start()
    reg = hardware_registry(body)
    assert reg.invoke("read_temperatures", {}) == {"ok": True, "readings": {"cpu": {"celsius": 51.2}}}
    reg.stop_all()
    body.stop()


def test_hardware_plugin_stays_off_in_a_body_without_the_sensor():
    reg = hardware_registry(load_embodiment("rover"))
    record = reg.records["desk_sensors"]
    assert record.state is PluginState.DISABLED
    assert "no hardware for: sensor.temperature" in record.error


def test_custom_device_must_implement_its_slot_interface(tmp_path):
    (tmp_path / "fake.py").write_text(
        "class NotASensor:\n    def __init__(self, name, config):\n        self.name = name\n")
    profile = {"name": "bad", "self_description": "test body",
               "sensors": {"x": {"type": "fake.py:NotASensor"}}}
    with pytest.raises(ValueError, match="does not implement Sensor"):
        build_embodiment(profile, base_dir=tmp_path)
    with pytest.raises(ValueError, match="no 'Missing'"):
        build_embodiment({**profile, "sensors": {"x": {"type": "fake.py:Missing"}}}, base_dir=tmp_path)


# ------------------------------------------------------------ ollama_provider

class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeOllama:
    def __init__(self, tags=("qwen2.5:0.5b", "qwen2.5:1.5b"), reply="Namaste! Main Aegis hoon.",
                 error=None):
        self.tags, self.reply, self.error, self.posts = tags, reply, error, []

    def get(self, url, timeout):
        return FakeResponse({"models": [{"name": t} for t in self.tags]})

    def post(self, url, json, timeout):
        self.posts.append((url, json))
        if url.endswith("/api/chat"):
            if self.error:
                raise self.error
            return FakeResponse({"message": {"content": self.reply}, "eval_count": 7,
                                 "done_reason": "stop"})
        return FakeResponse({})


def ollama_manager(monkeypatch, fake):
    from generation.models import build_manager, load_config
    config = load_config(str(EXAMPLES / "ollama_provider" / "models.ollama.yaml"))
    manager, selector = build_manager(config, ram_probe=lambda: 8000)
    monkeypatch.setattr(manager.provider_cls, "http", fake)
    return manager


def test_ollama_runtime_is_selected_from_config_and_generates(monkeypatch):
    fake = FakeOllama()
    manager = ollama_manager(monkeypatch, fake)
    assert manager.provider_cls.__name__ == "OllamaProvider"
    assert manager.usable() == ["qwen2.5-0.5b", "qwen2.5-1.5b"]   # no weight files needed
    output, info = manager.generate("qwen2.5-1.5b", [{"role": "user", "content": "kaun ho tum?"}])
    assert output.text == "Namaste! Main Aegis hoon." and output.completion_tokens == 7
    url, body = fake.posts[-1]
    assert url.endswith("/api/chat") and body["model"] == "qwen2.5:1.5b"
    assert body["options"]["num_predict"] == 200 and body["stream"] is False
    manager.close()
    assert fake.posts[-1][1] == {"model": "qwen2.5:1.5b", "keep_alive": 0}   # freed on unload


def test_ollama_reports_missing_model_and_timeouts(monkeypatch):
    import requests
    from generation.models import GenerationTimeout, ModelLoadError
    manager = ollama_manager(monkeypatch, FakeOllama(tags=("qwen2.5:0.5b",)))
    with pytest.raises(ModelLoadError, match="ollama pull qwen2.5:1.5b"):
        manager.generate("qwen2.5-1.5b", [{"role": "user", "content": "hi"}])
    slow = ollama_manager(monkeypatch, FakeOllama(error=requests.Timeout("slow")))
    with pytest.raises(GenerationTimeout):
        slow.generate("qwen2.5-0.5b", [{"role": "user", "content": "hi"}])


def test_unknown_runtime_is_a_clear_error(tmp_path):
    from generation.models.config import resolve_runtime
    with pytest.raises(ValueError, match="not a ModelProvider"):
        resolve_runtime("examples/hello_plugin/dice.py:DicePlugin")
    with pytest.raises(ValueError):
        resolve_runtime("nonsense")


# ------------------------------------------------------------ rover_demo

def test_rover_demo_script_runs_headless_offline(tmp_path, monkeypatch, capsys):
    import main
    from brain.memory import Memory
    monkeypatch.setattr(main, "Memory", lambda path: Memory(path=str(tmp_path / "m.json")))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("brain.planner.load_env_file", lambda: {})
    assert main.main(["-e", "rover", "--script",
                      str(EXAMPLES / "rover_demo" / "commands.txt")]) == 0
    out = capsys.readouterr().out
    assert out.count("[sim-speaker:") == 8              # every non-comment line got a reply
