"""Hardware abstraction interfaces: what the cognitive core may ask of a body.

The cognitive core (brain/, language/, generation/) never imports hardware.
Everything physical or platform-specific (microphones, speakers, motors,
sensors, screens) sits behind these Protocols, and an Embodiment
(hal/embodiment.py) bundles one implementation per slot. Swapping a desktop
for a rover, or real hardware for a simulation, changes the embodiment
profile, not the core.

Every device reports whether it is simulated, so Aegis never claims a
physical action that didn't happen.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Literal, Mapping, Protocol, runtime_checkable

__all__ = [
    "Device", "DeviceInfo", "Health", "Heard", "MotionBase", "MoveResult", "Reading", "Sensor",
    "SpeechInput", "SpeechOutput", "Spoken", "Switch", "Expression", "UserInterface",
    "Conversation", "SENSOR_UNITS",
]


@dataclass(frozen=True)
class Health:
    status: Literal["ok", "degraded", "unavailable", "failed"] = "ok"
    detail: str = ""
    metrics: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DeviceInfo:
    name: str                 # "front_distance", "pyttsx3", "sim-motion"
    kind: str                 # "speech_input", "motion", "sensor.distance", ...
    simulated: bool = False
    detail: str = ""


@runtime_checkable
class Device(Protocol):
    """Lifecycle shared by every device: start() before use, stop() always."""

    @property
    def info(self) -> DeviceInfo: ...
    def start(self) -> None: ...
    def stop(self) -> None: ...
    def health(self) -> Health: ...


# ------------------------------------------------------------------ sensors

SENSOR_UNITS = {"distance": "cm", "battery": "%", "temperature": "C", "bump": "bool",
                "presence": "bool", "light": "lux"}


@dataclass(frozen=True)
class Reading:
    sensor: str
    kind: str                 # a SENSOR_UNITS key
    value: float | bool | None
    unit: str
    timestamp: float = field(default_factory=time.time)
    ok: bool = True
    error: str | None = None
    simulated: bool = False


@runtime_checkable
class Sensor(Device, Protocol):
    kind: str

    def read(self) -> Reading: ...


# ------------------------------------------------------------------ actuators

@dataclass(frozen=True)
class MoveResult:
    requested_cm: float
    moved_cm: float           # less than requested when something blocked the way
    blocked: bool = False
    reason: str | None = None


@runtime_checkable
class MotionBase(Device, Protocol):
    """A mobile base: drive straight, turn in place, stop."""

    def move(self, direction: Literal["forward", "backward"], distance_cm: float) -> MoveResult: ...
    def turn(self, degrees: float) -> None: ...            # positive = right
    def halt(self) -> None: ...                            # stop moving now (stop() = shut down)
    def pose(self) -> dict: ...                            # {} when the base has no odometry


@runtime_checkable
class Switch(Device, Protocol):
    def set(self, on: bool) -> None: ...
    def state(self) -> bool | None: ...


@runtime_checkable
class Expression(Device, Protocol):
    """Face, LED eyes or any way of showing an expression."""

    def show(self, expression: str, intensity: float) -> None: ...


# ------------------------------------------------------------------ voice

@dataclass(frozen=True)
class Heard:
    ok: bool
    text: str = ""
    error: str | None = None
    error_kind: str | None = None   # "no_speech", "timeout", "offline", "unavailable", ...


@dataclass(frozen=True)
class Spoken:
    ok: bool
    detail: str = ""


@runtime_checkable
class SpeechInput(Device, Protocol):
    def listen(self, language: str | None = None, *,
               on_status: Callable[[str], None] | None = None,
               on_level: Callable[[float, bool], None] | None = None) -> Heard: ...
    def status(self) -> str: ...                           # one human-readable line


@runtime_checkable
class SpeechOutput(Device, Protocol):
    def speak(self, text: str, language: str | None = None) -> Spoken: ...
    def status(self) -> dict: ...                          # {"status": ..., "detail": ...}


# ------------------------------------------------------------------ UI

class Conversation(Protocol):
    """What a user interface may ask of the cognitive core. Planner satisfies it."""

    last_language: str | None

    def respond(self, user_text: str) -> str: ...
    def reset_conversation(self) -> None: ...


class UserInterface(Protocol):
    """A way for people to talk to Aegis: CLI, HTTP bridge + Godot, a phone
    client, a scripted test harness. run() blocks until the session ends."""

    name: str

    def run(self, conversation: Conversation) -> None: ...
    def stop(self) -> None: ...
