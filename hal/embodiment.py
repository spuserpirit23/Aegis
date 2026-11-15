"""Embodiments: one body = one profile = one set of device implementations.

A profile (embodiments/<name>.yaml) names an implementation for each slot:

    voice.input / voice.output     speech devices
    actuators.motion / expression  a mobile base, a face
    actuators.switches.<name>      relays
    sensors.<name>                 distance, battery, bump ...
    world                          the simulated world, when any sim device is used
    ui                             cli | bridge | headless
    self_description               what Aegis may truthfully say about its body
    plugins                        plugin overrides merged into plugins.yaml

The cognitive core receives only `self_description` (for its persona) and,
through the plugin registry, the devices a plugin declared capabilities for.
Capabilities are derived from the devices actually present, so a desktop has
no "actuator.motion" and motion plugins don't start there.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

import yaml

from . import devices, simulation
from .interfaces import (Expression, Health, MotionBase, Sensor, SpeechInput, SpeechOutput,
                         Switch)

log = logging.getLogger("aegis.hal")

PROFILE_DIR = Path(__file__).resolve().parent.parent / "embodiments"
EMBODIMENT_ENV = "AEGIS_EMBODIMENT"
DEFAULT_EMBODIMENT = "desktop"


@dataclass
class Embodiment:
    name: str
    self_description: str
    ui: str = "cli"
    speech_in: Any = None
    speech_out: Any = None
    motion: Any = None
    expression: Any = None
    switches: dict[str, Any] = field(default_factory=dict)
    sensors: dict[str, Any] = field(default_factory=dict)
    world: simulation.SimWorld | None = None
    plugins: dict[str, dict] = field(default_factory=dict)
    settings: dict[str, Any] = field(default_factory=dict)
    _started: list = field(default_factory=list, repr=False)

    # -- inventory ---------------------------------------------------

    def all_devices(self) -> list[Any]:
        found = [self.speech_in, self.speech_out, self.motion, self.expression,
                 *self.switches.values(), *self.sensors.values()]
        return [d for d in found if d is not None]

    @property
    def simulated(self) -> bool:
        return any(d.info.simulated for d in self.all_devices())

    def capabilities(self) -> frozenset[str]:
        caps: set[str] = set()
        if self.speech_in is not None:
            caps.add("voice.input")
        if self.speech_out is not None:
            caps.add("voice.output")
        if self.motion is not None:
            caps.add("actuator.motion")
        if self.expression is not None:
            caps.add("actuator.expression")
        if self.switches:
            caps.add("actuator.switch")
        for sensor in self.sensors.values():
            caps.add(f"sensor.{sensor.kind}")
        return frozenset(caps)

    def devices_for(self, capabilities: frozenset[str]) -> dict[str, Any]:
        """Devices a plugin may use, keyed by role, limited to its capabilities."""
        out: dict[str, Any] = {}
        if "actuator.motion" in capabilities and self.motion is not None:
            out["motion"] = self.motion
        if "actuator.expression" in capabilities and self.expression is not None:
            out["expression"] = self.expression
        if "actuator.switch" in capabilities:
            out.update({f"switch:{n}": s for n, s in self.switches.items()})
        for name, sensor in self.sensors.items():
            if f"sensor.{sensor.kind}" in capabilities:
                out[f"sensor:{name}"] = sensor
        return out

    # -- lifecycle ---------------------------------------------------

    def start(self) -> list[str]:
        """Start every device; a device that fails is dropped (and reported),
        never fatal. Returns the problems found."""
        problems = []
        for slot, device in self._slots():
            try:
                device.start()
                self._started.append(device)
            except Exception as exc:
                problems.append(f"{slot} ({device.info.name}) failed to start: {exc}")
                log.warning(problems[-1])
                self._drop(slot)
        return problems

    def stop(self) -> None:
        # Halt motion first, then shut everything down in reverse start order.
        if self.motion is not None:
            try:
                self.motion.halt()
            except Exception:
                pass
        while self._started:
            device = self._started.pop()
            try:
                device.stop()
            except Exception as exc:
                log.warning("device %s stop failed: %s", device.info.name, exc)

    def _slots(self):
        for slot in ("speech_in", "speech_out", "motion", "expression"):
            if getattr(self, slot) is not None:
                yield slot, getattr(self, slot)
        for name, s in self.switches.items():
            yield f"switch:{name}", s
        for name, s in self.sensors.items():
            yield f"sensor:{name}", s

    def _drop(self, slot: str) -> None:
        if slot.startswith("switch:"):
            self.switches.pop(slot.split(":", 1)[1], None)
        elif slot.startswith("sensor:"):
            self.sensors.pop(slot.split(":", 1)[1], None)
        else:
            setattr(self, slot, None)

    def status(self) -> dict:
        def row(device):
            try:
                h = device.health()
            except Exception as exc:
                h = Health("failed", str(exc))
            return {"name": device.info.name, "kind": device.info.kind,
                    "simulated": device.info.simulated, "health": h.status, "detail": h.detail}

        return {"name": self.name, "ui": self.ui, "simulated": self.simulated,
                "capabilities": sorted(self.capabilities()),
                "devices": {slot: row(d) for slot, d in self._slots()},
                "pose": self.motion.pose() if self.motion is not None else None}


# ------------------------------------------------------------------ factories

def _need_world(ctx: dict) -> simulation.SimWorld:
    if ctx.get("world") is None:
        ctx["world"] = simulation.SimWorld.from_config(ctx.get("world_config"))
    return ctx["world"]


SPEECH_OUTPUT: dict[str, Callable[[dict, dict], Any]] = {
    "auto": lambda cfg, ctx: devices.auto_speech_output(),
    "pyttsx3": lambda cfg, ctx: devices.Pyttsx3SpeechOutput(),
    "espeak": lambda cfg, ctx: devices.EspeakSpeechOutput(voices=cfg.get("voices")),
    "console": lambda cfg, ctx: devices.ConsoleSpeechOutput(),
    "simulated": lambda cfg, ctx: simulation.SimulatedSpeechOutput(echo=bool(cfg.get("echo", True))),
    "none": lambda cfg, ctx: None,
}
SPEECH_INPUT: dict[str, Callable[[dict, dict], Any]] = {
    "google": lambda cfg, ctx: devices.GoogleSpeechInput(),
    "simulated": lambda cfg, ctx: simulation.SimulatedSpeechInput(cfg.get("script", ())),
    "none": lambda cfg, ctx: None,
}
MOTION: dict[str, Callable[[dict, dict], Any]] = {
    "simulated": lambda cfg, ctx: simulation.SimulatedMotion(_need_world(ctx)),
    "serial": lambda cfg, ctx: devices.SerialMotion(str(cfg["port"]), int(cfg.get("baudrate", 115200))),
    "none": lambda cfg, ctx: None,
}
SENSORS: dict[str, Callable[[str, dict, dict], Any]] = {
    "sim_distance": lambda name, cfg, ctx: simulation.SimulatedDistanceSensor(_need_world(ctx), name),
    "sim_bump": lambda name, cfg, ctx: simulation.SimulatedBumpSensor(_need_world(ctx), name),
    "sim_battery": lambda name, cfg, ctx: simulation.SimulatedBattery(_need_world(ctx), name),
}
SWITCHES: dict[str, Callable[[str, dict, dict], Any]] = {
    "simulated": lambda name, cfg, ctx: simulation.SimulatedSwitch(name),
}
EXPRESSION: dict[str, Callable[[dict, dict], Any]] = {
    "simulated": lambda cfg, ctx: simulation.SimulatedExpression(),
    "none": lambda cfg, ctx: None,
}


def import_object(ref: str, base_dir: Path | None = None) -> Any:
    """Load "package.module:attr" or "path/to/file.py:attr" (a relative path is
    resolved against ``base_dir``, e.g. the profile's folder)."""
    target, sep, attr = str(ref).rpartition(":")
    if not sep or not target or not attr:
        raise ValueError(f"'{ref}' is not 'module:attr' or 'file.py:attr'")
    if target.endswith(".py"):
        path = Path(target).expanduser()
        if not path.is_absolute():
            path = (base_dir or Path.cwd()) / path
        if not path.exists():
            raise ValueError(f"'{ref}': file {path} not found")
        module_name = f"aegis_ext_{path.stem}_{abs(hash(str(path.resolve())))}"
        module = sys.modules.get(module_name)
        if module is None:
            spec = importlib.util.spec_from_file_location(module_name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
    else:
        module = importlib.import_module(target)
    try:
        return getattr(module, attr)
    except AttributeError:
        raise ValueError(f"'{ref}': {target} has no '{attr}'") from None


# Interface each slot's device must implement (checked for custom types).
_SLOT_PROTOCOL = {"voice.input": SpeechInput, "voice.output": SpeechOutput,
                  "actuators.motion": MotionBase, "actuators.expression": Expression,
                  "actuators.switches": Switch, "sensors": Sensor}


def _pick(table: dict, spec: Any, slot: str):
    spec = {"type": spec} if isinstance(spec, str) else dict(spec or {"type": "none"})
    kind = str(spec.get("type", "none"))
    if ":" in kind:
        return "custom", spec          # "module:Factory" or "file.py:Factory"
    if kind not in table:
        raise ValueError(f"{slot}: unknown type '{kind}' (choose from {', '.join(sorted(table))}, "
                         f"or 'module:Factory' for your own device)")
    return kind, spec


def _custom(spec: dict, slot: str, name: str, base_dir: Path | None) -> Any:
    """Your own device: Factory(name=..., config={...profile keys except type})."""
    factory = import_object(spec["type"], base_dir)
    device = factory(name=name, config={k: v for k, v in spec.items() if k != "type"})
    protocol = _SLOT_PROTOCOL[slot.split(".")[0] if slot.startswith("sensors") else
                              ("actuators.switches" if slot.startswith("actuators.switches") else slot)]
    if not isinstance(device, protocol):
        raise ValueError(f"{slot}: {spec['type']} returned {type(device).__name__}, which does not "
                         f"implement {protocol.__name__} (see hal/interfaces.py)")
    return device


def build_embodiment(profile: Mapping[str, Any], base_dir: Path | None = None) -> Embodiment:
    """Construct (not start) an embodiment from a profile mapping. ``base_dir``
    resolves relative 'file.py:Factory' device types (the profile's folder)."""
    ctx: dict[str, Any] = {"world_config": profile.get("world")}
    voice = profile.get("voice") or {}
    actuators = profile.get("actuators") or {}

    def make(table, spec, slot, name, *args):
        kind, cfg = _pick(table, spec, slot)
        if kind == "custom":
            return _custom(cfg, slot, name, base_dir)
        return table[kind](*args, cfg, ctx)

    speech_in = make(SPEECH_INPUT, voice.get("input"), "voice.input", "microphone")
    speech_out = make(SPEECH_OUTPUT, voice.get("output"), "voice.output", "speaker")
    motion = make(MOTION, actuators.get("motion"), "actuators.motion", "motion")
    expression = make(EXPRESSION, actuators.get("expression"), "actuators.expression", "expression")
    switches = {name: make(SWITCHES, spec, f"actuators.switches.{name}", name, name)
                for name, spec in (actuators.get("switches") or {}).items()}
    sensors = {name: make(SENSORS, spec, f"sensors.{name}", name, name)
               for name, spec in (profile.get("sensors") or {}).items()}

    ui = str(profile.get("ui", "cli"))
    if ui not in ("cli", "bridge", "headless"):
        raise ValueError(f"ui: unknown type '{ui}' (cli, bridge or headless)")
    description = str(profile.get("self_description") or "").strip()
    if not description:
        raise ValueError("self_description is required: what Aegis may truthfully say about its body")
    return Embodiment(
        name=str(profile.get("name", "unnamed")), self_description=description, ui=ui,
        speech_in=speech_in, speech_out=speech_out, motion=motion, expression=expression,
        switches=switches, sensors=sensors, world=ctx.get("world"),
        plugins={str(k): dict(v or {}) for k, v in (profile.get("plugins") or {}).items()},
        settings=dict(profile.get("settings") or {}),
    )


def available_profiles(directory: Path = PROFILE_DIR) -> list[str]:
    return sorted(p.stem for p in directory.glob("*.yaml"))


def load_embodiment(name_or_path: str | None = None, env: Mapping[str, str] = os.environ,
                    directory: Path = PROFILE_DIR) -> Embodiment:
    """Load a profile by name (embodiments/<name>.yaml) or path."""
    name = name_or_path or env.get(EMBODIMENT_ENV) or DEFAULT_EMBODIMENT
    path = Path(name) if name.endswith((".yaml", ".yml")) else directory / f"{name}.yaml"
    if not path.exists():
        raise ValueError(f"no embodiment profile '{name}' (available: {', '.join(available_profiles(directory))})")
    profile = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    profile.setdefault("name", path.stem)
    return build_embodiment(profile, base_dir=path.resolve().parent)
