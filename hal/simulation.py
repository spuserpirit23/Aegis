"""Simulated hardware: a 2D world shared by simulated devices.

The world is a rectangular room (walls) with circular obstacles. The
simulated motion base drives through it and stops short of anything in its
way; the distance sensor ray-casts from the robot's front; the bump sensor
reports the last blocked move; the battery drains with distance driven.
Every reading and result carries simulated=True.

Speech: SimulatedSpeechInput replays scripted utterances (or reports "no
speech"); SimulatedSpeechOutput records what Aegis would have said.
"""
from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable

from .interfaces import DeviceInfo, Health, Heard, MoveResult, Reading, Spoken

ROBOT_RADIUS_CM = 15.0


@dataclass
class Obstacle:
    x: float
    y: float
    radius: float
    name: str = "obstacle"


@dataclass
class SimWorld:
    width_cm: float = 400.0
    height_cm: float = 300.0
    obstacles: list[Obstacle] = field(default_factory=list)
    x: float = 200.0                 # robot centre
    y: float = 150.0
    heading: float = 0.0             # degrees; 0 = +y ("north"), 90 = +x
    battery_pct: float = 100.0
    drain_pct_per_m: float = 0.5
    last_blocked: bool = False
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def from_config(cls, cfg: dict | None) -> "SimWorld":
        cfg = dict(cfg or {})
        width, height = cfg.get("room_cm", [400, 300])
        start = cfg.get("start", {})
        return cls(width_cm=float(width), height_cm=float(height),
                   obstacles=[Obstacle(float(o["x"]), float(o["y"]), float(o.get("radius", 20)),
                                       str(o.get("name", "obstacle")))
                              for o in cfg.get("obstacles", [])],
                   x=float(start.get("x", width / 2)), y=float(start.get("y", height / 2)),
                   heading=float(start.get("heading", 0)),
                   battery_pct=float(cfg.get("battery_pct", 100)),
                   drain_pct_per_m=float(cfg.get("drain_pct_per_m", 0.5)))

    def _direction(self, sign: int) -> tuple[float, float]:
        rad = math.radians(self.heading)
        return sign * math.sin(rad), sign * math.cos(rad)

    def free_distance(self, sign: int = 1) -> tuple[float, str]:
        """How far the robot's centre can travel before touching something."""
        dx, dy = self._direction(sign)
        best, what = math.inf, "nothing"
        # Walls: the robot's edge reaches the wall when its centre is RADIUS away.
        for t, name in (((self.width_cm - ROBOT_RADIUS_CM - self.x) / dx if dx > 0 else math.inf, "wall"),
                        ((ROBOT_RADIUS_CM - self.x) / dx if dx < 0 else math.inf, "wall"),
                        ((self.height_cm - ROBOT_RADIUS_CM - self.y) / dy if dy > 0 else math.inf, "wall"),
                        ((ROBOT_RADIUS_CM - self.y) / dy if dy < 0 else math.inf, "wall")):
            if 0 <= t < best:
                best, what = t, name
        for o in self.obstacles:
            # Ray from centre vs circle of radius (o.radius + robot radius).
            fx, fy = self.x - o.x, self.y - o.y
            r = o.radius + ROBOT_RADIUS_CM
            b = fx * dx + fy * dy
            c = fx * fx + fy * fy - r * r
            if c <= 1e-6:
                # Touching (or overlapping) it: only movement INTO it is blocked;
                # driving away or along it is free.
                if b < -1e-6 and 0 < best:
                    best, what = 0.0, o.name
                continue
            disc = b * b - c
            if disc < 0:
                continue
            t = -b - math.sqrt(disc)
            if 0 <= t < best:
                best, what = t, o.name
        return max(0.0, best), what

    def move(self, sign: int, distance: float) -> MoveResult:
        with self.lock:
            if self.battery_pct <= 0:
                return MoveResult(distance, 0.0, True, "battery empty")
            free, what = self.free_distance(sign)
            travel = min(distance, free)
            dx, dy = self._direction(sign)
            self.x += dx * travel
            self.y += dy * travel
            self.battery_pct = max(0.0, self.battery_pct - travel / 100 * self.drain_pct_per_m)
            self.last_blocked = travel < distance - 1e-6
            return MoveResult(distance, round(travel, 1), self.last_blocked,
                              f"stopped before {what}" if self.last_blocked else None)

    def turn(self, degrees: float) -> None:
        with self.lock:
            self.heading = (self.heading + degrees) % 360

    def pose(self) -> dict:
        with self.lock:
            return {"x_cm": round(self.x, 1), "y_cm": round(self.y, 1),
                    "heading_deg": round(self.heading, 1)}


class _SimDevice:
    def __init__(self, name: str, kind: str, detail: str = ""):
        self._info = DeviceInfo(name, kind, simulated=True, detail=detail)
        self.running = False

    @property
    def info(self) -> DeviceInfo:
        return self._info

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def health(self) -> Health:
        return Health("ok" if self.running else "unavailable", "simulated")


class SimulatedMotion(_SimDevice):
    def __init__(self, world: SimWorld, name: str = "sim-motion"):
        super().__init__(name, "motion", "simulated mobile base")
        self.world = world

    def move(self, direction: str, distance_cm: float) -> MoveResult:
        return self.world.move(1 if direction == "forward" else -1, float(distance_cm))

    def turn(self, degrees: float) -> None:
        self.world.turn(float(degrees))

    def halt(self) -> None:          # nothing keeps moving between commands in the sim
        pass

    def pose(self) -> dict:
        return self.world.pose()


class SimulatedDistanceSensor(_SimDevice):
    kind = "distance"

    def __init__(self, world: SimWorld, name: str = "front_distance", max_cm: float = 400.0):
        super().__init__(name, "sensor.distance", "simulated front range finder")
        self.world, self.max_cm = world, max_cm

    def read(self) -> Reading:
        free, _ = self.world.free_distance(1)
        value = round(min(free, self.max_cm), 1)
        return Reading(self.info.name, "distance", value, "cm", simulated=True)


class SimulatedBumpSensor(_SimDevice):
    kind = "bump"

    def __init__(self, world: SimWorld, name: str = "bumper"):
        super().__init__(name, "sensor.bump", "true after a blocked move")
        self.world = world

    def read(self) -> Reading:
        return Reading(self.info.name, "bump", bool(self.world.last_blocked), "bool", simulated=True)


class SimulatedBattery(_SimDevice):
    kind = "battery"

    def __init__(self, world: SimWorld, name: str = "battery"):
        super().__init__(name, "sensor.battery", "drains with distance driven")
        self.world = world

    def read(self) -> Reading:
        return Reading(self.info.name, "battery", round(self.world.battery_pct, 1), "%",
                       simulated=True)


class SimulatedSwitch(_SimDevice):
    def __init__(self, name: str):
        super().__init__(name, "switch", "simulated relay")
        self._on = False

    def set(self, on: bool) -> None:
        self._on = bool(on)

    def state(self) -> bool:
        return self._on


class SimulatedExpression(_SimDevice):
    def __init__(self, name: str = "sim-face"):
        super().__init__(name, "expression", "records the last expression")
        self.shown: list[tuple[str, float]] = []

    def show(self, expression: str, intensity: float) -> None:
        self.shown.append((expression, intensity))


class SimulatedSpeechInput(_SimDevice):
    """Replays scripted utterances; when the script runs out, hears nothing."""

    def __init__(self, script: Iterable[str] = (), name: str = "sim-microphone"):
        super().__init__(name, "speech_input", "scripted utterances")
        self.queue: deque[str] = deque(script)

    def say(self, text: str) -> None:
        self.queue.append(text)

    def listen(self, language=None, *, on_status=None, on_level=None) -> Heard:
        if on_status:
            on_status("transcribing")
        if not self.queue:
            return Heard(False, error="No speech detected", error_kind="no_speech")
        return Heard(True, self.queue.popleft())

    def status(self) -> str:
        return f"simulated microphone: {len(self.queue)} scripted utterance(s) queued"


class SimulatedSpeechOutput(_SimDevice):
    """Records utterances instead of playing audio; optionally echoes them."""

    def __init__(self, name: str = "sim-speaker", echo: bool = False):
        super().__init__(name, "speech_output", "records speech instead of playing it")
        self.spoken: list[tuple[str, str | None]] = []
        self.echo = echo

    def speak(self, text: str, language: str | None = None) -> Spoken:
        self.spoken.append((text, language))
        if self.echo:
            print(f"[sim-speaker:{language or '?'}] {text}")
        return Spoken(True, "recorded (simulated)")

    def status(self) -> dict:
        return {"status": "OK", "detail": f"simulated: {len(self.spoken)} utterance(s) recorded"}
