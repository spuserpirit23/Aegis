"""Hardware abstraction: simulation, embodiment profiles, capability gating,
and the same cognitive core running in two independent embodiments
(desktop-style voice agent and simulated rover). No real hardware is used."""
import json

import pytest

from brain import permission
from hal import build_embodiment, load_embodiment
from hal.devices import ConsoleSpeechOutput, EspeakSpeechOutput
from hal.interfaces import MotionBase, Sensor, SpeechInput, SpeechOutput
from hal.simulation import (Obstacle, SimulatedDistanceSensor, SimulatedMotion,
                            SimulatedSpeechInput, SimulatedSpeechOutput, SimWorld)
from hal.ui import CliUI, HeadlessUI
from plugins import PluginRegistry, PluginsConfig, PluginState
from plugins.registry import merge_profile_plugins

ROVER_START = {"x": 200, "y": 60, "heading": 0}


@pytest.fixture(autouse=True)
def clean_permissions():
    before = dict(permission.SKILL_MIN_STATUS)
    yield
    for name in list(permission.SKILL_MIN_STATUS):
        if name not in before:
            permission.unregister_skill(name)


def rover_profile(script=(), **extra):
    return {
        "name": "rover-test", "ui": "headless",
        "voice": {"input": {"type": "simulated", "script": list(script)},
                  "output": {"type": "simulated", "echo": False}},
        "actuators": {"motion": "simulated"},
        "sensors": {"front_distance": "sim_distance", "bumper": "sim_bump",
                    "battery": "sim_battery"},
        "world": {"room_cm": [400, 300], "start": ROVER_START,
                  "obstacles": [{"name": "chair", "x": 200, "y": 180, "radius": 25}]},
        "plugins": {"robot": {"enabled": True, "settings": {"confirm_motion": False,
                                                            "max_distance_cm": 150}}},
        "self_description": "A SIMULATED rover in a simulated room; nothing physical moves.",
        **extra,
    }


def voice_agent_profile(script=()):
    """Desktop-like body (voice only, no motion) with simulated voice devices."""
    return {"name": "voice-test", "ui": "headless",
            "voice": {"input": {"type": "simulated", "script": list(script)},
                      "output": {"type": "simulated", "echo": False}},
            "self_description": "A desktop assistant with no body; it cannot move."}


# ------------------------------------------------------------ simulation

def test_sim_world_blocks_at_obstacles_and_walls():
    world = SimWorld(obstacles=[Obstacle(200, 180, 25, "chair")], x=200, y=60)
    motion, sensor = SimulatedMotion(world), SimulatedDistanceSensor(world)
    assert sensor.read().value == 80.0                    # 180 - 25 - 15 (robot) - 60
    result = motion.move("forward", 150)
    assert (result.moved_cm, result.blocked, result.reason) == (80.0, True, "stopped before chair")
    assert sensor.read().value == 0.0 and world.last_blocked
    motion.turn(90)                                       # now facing +x (east)
    assert sensor.read().value == 185.0                   # 400 - 15 - 200
    assert motion.move("backward", 50).blocked is False
    assert motion.pose() == {"x_cm": 150.0, "y_cm": 140.0, "heading_deg": 90.0}
    assert round(world.battery_pct, 2) == 99.35           # 130 cm at 0.5 %/m


def test_touching_an_obstacle_blocks_only_movement_into_it():
    world = SimWorld(obstacles=[Obstacle(200, 180, 25, "chair")], x=200, y=140)  # touching
    motion = SimulatedMotion(world)
    assert motion.move("forward", 10).moved_cm == 0.0     # into the chair
    assert motion.move("backward", 10).moved_cm == 10.0   # away from it


def test_guest_cannot_drive_but_anyone_can_stop(tmp_path, monkeypatch):
    from tests.fakes import FakeClient, call
    body = build_embodiment(rover_profile())
    body.start()
    client = FakeClient([call("robot_move", direction="forward", distance_cm=20),
                         call("robot_stop", "c2")], "I can't drive for a guest, but I've stopped.")
    planner = planner_in(body, tmp_path, monkeypatch, client)
    planner.respond("drive forward then stop")
    results = [json.loads(r["result"][0]["text"]) for r in client.function_results(1)]
    assert results[0]["ok"] is False and "requires a claimed identity" in results[0]["error"]
    assert results[1] == {"ok": True, "stopped": True, "simulated": True}
    assert body.world.y == 60                              # never moved
    planner.close()
    body.stop()


def test_sim_battery_empty_stops_motion():
    world = SimWorld(battery_pct=0)
    assert SimulatedMotion(world).move("forward", 10).reason == "battery empty"


def test_simulated_devices_satisfy_the_interfaces():
    world = SimWorld()
    assert isinstance(SimulatedMotion(world), MotionBase)
    assert isinstance(SimulatedDistanceSensor(world), Sensor)
    assert isinstance(SimulatedSpeechInput(), SpeechInput)
    assert isinstance(SimulatedSpeechOutput(), SpeechOutput)
    assert isinstance(ConsoleSpeechOutput(), SpeechOutput)
    reading = SimulatedDistanceSensor(world).read()
    assert reading.simulated and reading.unit == "cm"


def test_simulated_speech_replays_script_then_hears_nothing():
    mic = SimulatedSpeechInput(["hello"])
    assert mic.listen().text == "hello"
    assert mic.listen().error_kind == "no_speech"
    speaker = SimulatedSpeechOutput()
    assert speaker.speak("namaste", "hi").ok and speaker.spoken == [("namaste", "hi")]


# ------------------------------------------------------------ real-device adapters (no hardware)

def test_espeak_output_builds_the_command_and_falls_back_when_missing():
    calls = []
    out = EspeakSpeechOutput(binary="/usr/bin/espeak-ng", runner=lambda cmd, **kw: calls.append(cmd))
    assert out.speak("namaste", "hi").ok
    assert calls == [["/usr/bin/espeak-ng", "-v", "hi", "namaste"]]
    missing = EspeakSpeechOutput(binary=None, runner=lambda *a, **k: None)
    missing.binary = None
    assert missing.speak("hello").ok is False
    assert missing.status()["status"] == "UNAVAILABLE"


# ------------------------------------------------------------ profiles

@pytest.mark.parametrize("name,caps", [
    ("desktop", {"voice.input", "voice.output"}),
    ("rover", {"actuator.motion", "sensor.distance", "sensor.bump", "sensor.battery",
               "voice.output"}),
    ("mobile", set()),
    ("smart_home", {"voice.input", "voice.output"}),
])
def test_shipped_profiles_load_with_the_right_capabilities(name, caps):
    body = load_embodiment(name)                          # built, not started: no devices touched
    assert body.name == name and body.capabilities() == caps
    assert body.self_description


def test_rover_profile_is_marked_simulated_and_describes_itself_honestly():
    body = load_embodiment("rover")
    assert body.simulated and "SIMULATED" in body.self_description
    assert body.plugins["robot"]["enabled"] is True


def test_profile_validation_errors():
    with pytest.raises(ValueError, match="unknown type 'jetpack'"):
        build_embodiment({**voice_agent_profile(), "actuators": {"motion": "jetpack"}})
    with pytest.raises(ValueError, match="self_description"):
        build_embodiment({"name": "x"})
    with pytest.raises(ValueError, match="no embodiment profile"):
        load_embodiment("teleporter")


def test_device_that_fails_to_start_is_dropped_not_fatal():
    profile = {**voice_agent_profile(),
               "actuators": {"motion": {"type": "serial", "port": "/dev/aegis-does-not-exist"}}}
    body = build_embodiment(profile)
    assert "actuator.motion" in body.capabilities()
    problems = body.start()
    assert problems and "motion" in problems[0]
    assert body.motion is None and "actuator.motion" not in body.capabilities()
    body.stop()


def test_devices_for_limits_hardware_to_declared_capabilities():
    body = build_embodiment(rover_profile())
    assert set(body.devices_for(frozenset({"actuator.motion"}))) == {"motion"}
    assert set(body.devices_for(frozenset({"sensor.battery"}))) == {"sensor:battery"}
    assert body.devices_for(frozenset({"network"})) == {}


def test_profile_plugin_entries_merge_over_plugins_yaml():
    cfg = PluginsConfig(plugins={"robot": {"enabled": False, "settings": {"max_distance_cm": 50,
                                                                          "driver": "simulated"}}})
    merge_profile_plugins(cfg, {"robot": {"enabled": True, "settings": {"max_distance_cm": 150}}})
    assert cfg.entry("robot") == {"enabled": True,
                                  "settings": {"max_distance_cm": 150, "driver": "simulated"}}


# ------------------------------------------------------------ capability gating

def registry_with(body):
    cfg = PluginsConfig()
    merge_profile_plugins(cfg, body.plugins)
    merge_profile_plugins(cfg, {"robot": {"enabled": True}})
    reg = PluginRegistry(cfg, env={}, embodiment=body)
    reg.discover()
    reg.start_all()
    return reg


def test_motion_plugin_stays_off_in_a_body_without_motion():
    body = build_embodiment(voice_agent_profile())
    reg = registry_with(body)
    record = reg.records["robot"]
    assert record.state is PluginState.DISABLED
    assert record.error == "embodiment 'voice-test' has no hardware for: actuator.motion"
    assert "robot_move" not in permission.SKILL_MIN_STATUS


def test_robot_plugin_drives_the_embodiment_and_reads_its_sensors():
    body = build_embodiment(rover_profile())
    body.start()
    reg = registry_with(body)
    assert reg.records["robot"].state is PluginState.RUNNING
    moved = reg.invoke("robot_move", {"direction": "forward", "distance_cm": 150})
    assert moved["ok"] and moved["moved_cm"] == 80.0 and moved["blocked"] is True
    assert moved["reason"] == "stopped before chair" and moved["simulated"] is True
    status = reg.invoke("robot_status", {})
    assert status["driver"] == "embodiment"
    assert status["sensors"]["front_distance"]["value"] == 0.0
    assert status["sensors"]["bumper"]["value"] is True
    assert status["sensors"]["battery"]["value"] == 99.6
    reg.stop_all()
    body.stop()
    assert body.world.y == 140.0                          # the plugin moved the shared world


# ------------------------------------------------------------ persona

def test_mind_prompt_uses_the_embodiment_description():
    from brain.mind import Mind
    mind = Mind().load()
    default = mind.as_prompt()
    assert "Physical integration" in default              # identity.yaml note, no embodiment
    rover = mind.as_prompt(embodiment="A SIMULATED rover; nothing physical moves.")
    assert "Current embodiment: A SIMULATED rover; nothing physical moves." in rover
    assert "Physical integration" not in rover
    compact = mind.as_compact_prompt(embodiment="A SIMULATED rover.")
    assert "Embodiment: A SIMULATED rover." in compact


# ------------------------------------------------------------ the core in two embodiments

def planner_in(body, tmp_path, monkeypatch, client=None):
    from tests.fakes import online_planner, offline_planner
    monkeypatch.setenv("AEGIS_PLUGINS", "1")
    monkeypatch.setenv("AEGIS_PLUGINS_CONFIG", str(tmp_path / "none.yaml"))  # all defaults off
    from brain import planner as planner_module
    real = planner_module.Planner

    class BodyPlanner(real):
        def __init__(self, memory, verifiers=None, embodiment=None):
            super().__init__(memory, verifiers, embodiment=body)

    monkeypatch.setattr(planner_module, "Planner", BodyPlanner)
    path = str(tmp_path / "memory.json")
    return online_planner(path, client) if client is not None else offline_planner(path)


def test_rover_embodiment_end_to_end_with_simulated_voice(tmp_path, monkeypatch):
    from tests.fakes import FakeClient, call
    body = build_embodiment(rover_profile(script=["drive forward one and a half metres",
                                                  "what's ahead of you?"]))
    body.start()
    client = FakeClient([call("robot_move", direction="forward", distance_cm=150)],
                        "I stopped after 80 cm: the chair is in the way.",
                        [call("robot_status", "c2")], "The chair is right in front of me.")
    planner = planner_in(body, tmp_path, monkeypatch, client)
    planner.set_user("Sam")                                # robot_move needs a claimed identity
    ui = HeadlessUI(body)                                  # reads the simulated microphone
    ui.run(planner)

    assert [line for line, _ in ui.transcript] == ["drive forward one and a half metres",
                                                   "what's ahead of you?"]
    moved = json.loads(client.function_results(1)[0]["result"][0]["text"])
    assert moved["moved_cm"] == 80.0 and moved["blocked"] is True
    status = json.loads(client.function_results(3)[0]["result"][0]["text"])
    assert status["sensors"]["front_distance"]["value"] == 0.0
    assert "SIMULATED rover" in client.calls[0]["system_instruction"]
    assert body.speech_out.spoken[0][0] == "I stopped after 80 cm: the chair is in the way."
    assert planner.provider_info()["embodiment"]["name"] == "rover-test"
    planner.close()
    body.stop()


def test_voice_agent_embodiment_runs_the_same_core_without_motion(tmp_path, monkeypatch):
    from tests.fakes import FakeClient
    body = build_embodiment(voice_agent_profile(script=["hello there, how are you today?"]))
    body.start()
    client = FakeClient("I'm well, thanks for asking!")
    planner = planner_in(body, tmp_path, monkeypatch, client)
    assert not any(t["name"].startswith("robot_") for t in planner.tools)
    HeadlessUI(body).run(planner)
    assert body.speech_out.spoken == [("I'm well, thanks for asking!", "en")]
    assert "cannot move" in client.calls[0]["system_instruction"]
    planner.close()
    body.stop()


def test_bridge_speaks_and_listens_through_the_embodiment(tmp_path, monkeypatch):
    from aegis_bridge import AegisBridge
    body = build_embodiment(voice_agent_profile(script=["hello"]))
    body.start()
    planner = planner_in(body, tmp_path, monkeypatch)
    bridge = AegisBridge(planner, embodiment=body)
    bridge.respond("hello")
    assert body.speech_out.spoken and body.speech_out.spoken[0][0] == bridge.reply
    assert bridge._tts_engine() == "sim-speaker"
    heard = bridge._listen(None, None)
    assert heard.ok and heard.text == "hello"
    assert bridge.embodiment_state()["name"] == "voice-test"
    assert "simulated microphone" in bridge.mic_probe()
    planner.close()
    body.stop()


def test_cli_ui_types_and_listens(tmp_path, monkeypatch, capsys):
    body = build_embodiment(voice_agent_profile(script=["thanks"]))
    body.start()
    planner = planner_in(body, tmp_path, monkeypatch)
    inputs = iter(["hello", "", "exit"])                  # typed, then Enter = microphone
    CliUI(body, input_fn=lambda prompt: next(inputs)).run(planner)
    out = capsys.readouterr().out
    assert "you said: thanks" in out
    assert len(body.speech_out.spoken) == 2
    planner.close()
    body.stop()


def test_main_runs_the_rover_headless_from_a_script(tmp_path, monkeypatch, capsys):
    import main
    from brain.memory import Memory
    monkeypatch.setattr(main, "Memory", lambda path: Memory(path=str(tmp_path / "m.json")))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("brain.planner.load_env_file", lambda: {})
    script = tmp_path / "commands.txt"
    script.write_text("# comment lines are skipped\nhello\nthank you\n", encoding="utf-8")
    assert main.main(["--embodiment", "rover", "--script", str(script)]) == 0
    out = capsys.readouterr().out
    assert "Embodiment: rover (simulated)" in out and "actuator.motion" in out
    assert out.count("[sim-speaker:") == 2                # both replies "spoken" (recorded)
    assert main.main(["--list-embodiments"]) == 0
