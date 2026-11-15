"""Custom robot capabilities: movement and sensing through the HAL.

Inside an embodiment (hal/), the plugin drives the embodiment's motion base
and reads its sensors; it starts only when the body has motion hardware.
Without an embodiment (standalone tools, tests) it uses its own driver:

  driver: simulated   an unbounded imaginary pose, nothing moves
  driver: serial      hal.devices.SerialMotion's line protocol (needs pyserial)

Every result says whether it was simulated, so Aegis never claims a real
movement. Safety: distances and turns are capped, motion can require the
speaker's "yes", and robot_stop is open to every speaker and never needs
confirmation.
"""
from __future__ import annotations

import math
import threading

from hal.devices import SerialMotion
from hal.interfaces import MoveResult
from plugins.api import (Health, Plugin, PluginConfigError, PluginManifest, SkillError,
                         SkillSpec, ok)


class SimulatedRobotDriver:
    """Standalone fallback: an open plane with no walls or obstacles. Inside
    an embodiment, hal.simulation's world-aware motion is used instead."""

    simulated = True

    def __init__(self):
        self.x = self.y = 0.0
        self.heading = 0.0  # degrees, 0 = facing +y
        self.lock = threading.Lock()

    def move(self, direction: str, distance_cm: float):
        sign = 1 if direction == "forward" else -1
        with self.lock:
            rad = math.radians(self.heading)
            self.x += sign * distance_cm * math.sin(rad)
            self.y += sign * distance_cm * math.cos(rad)
        return MoveResult(distance_cm, distance_cm)

    def turn(self, degrees: float) -> None:
        with self.lock:
            self.heading = (self.heading + degrees) % 360

    def stop(self) -> None:
        pass

    def pose(self) -> dict:
        with self.lock:
            return {"x_cm": round(self.x, 1), "y_cm": round(self.y, 1),
                    "heading_deg": round(self.heading, 1)}

    def close(self) -> None:
        pass


class HalMotionDriver:
    """Adapts a hal MotionBase to the plugin's driver calls; device errors
    become SkillErrors. ``owns`` = this driver started the device and stops it."""

    def __init__(self, device, owns: bool = False):
        self.device = device
        self.owns = owns
        self.simulated = bool(device.info.simulated)

    def _call(self, fn, *args):
        try:
            return fn(*args)
        except SkillError:
            raise
        except Exception as exc:
            raise SkillError(str(exc)) from exc

    def move(self, direction: str, distance_cm: float):
        return self._call(self.device.move, direction, distance_cm)

    def turn(self, degrees: float) -> None:
        self._call(self.device.turn, degrees)

    def stop(self) -> None:
        self._call(self.device.halt)

    def pose(self) -> dict:
        return self.device.pose()

    def close(self) -> None:
        if self.owns:
            self.device.stop()


class SerialRobotDriver(HalMotionDriver):
    """Standalone serial base: hal.devices.SerialMotion, started and owned here."""

    def __init__(self, port: str, baudrate: int = 115200, serial_factory=None):
        device = SerialMotion(port, baudrate, serial_factory=serial_factory)
        try:
            device.start()
        except RuntimeError as exc:
            raise PluginConfigError(f"robot: {exc}") from exc
        super().__init__(device, owns=True)

    @property
    def conn(self):
        return self.device.conn


class RobotPlugin(Plugin):
    manifest = PluginManifest(
        name="robot", version="1.1.0", api_version="1.0",
        description="Move the robot body: drive, turn, stop and report status and sensors.",
        capabilities=frozenset({"actuator.motion", "sensor.distance", "sensor.bump",
                                "sensor.battery"}),
        config_defaults={"driver": "simulated", "serial_port": "", "baudrate": 115200,
                         "max_distance_cm": 100, "confirm_motion": True},
    )

    def __init__(self, driver=None):
        super().__init__()
        self._injected = driver
        self.driver = None
        self.kind = "simulated"

    def configure(self, ctx):
        super().configure(ctx)
        self.body_motion = ctx.device("motion")
        self.kind = "embodiment" if self.body_motion is not None else \
            str(ctx.setting("driver", "simulated")).lower()
        if self.kind not in ("embodiment", "simulated", "serial"):
            raise PluginConfigError(f"robot: unknown driver '{self.kind}'")
        if self.kind == "serial" and not ctx.setting("serial_port") and self._injected is None:
            raise PluginConfigError("robot: driver 'serial' needs settings.serial_port")
        self.max_distance = max(1.0, float(ctx.setting("max_distance_cm", 100)))
        self.confirm = bool(ctx.setting("confirm_motion", True))

    def active_capabilities(self):
        return frozenset({"actuator.motion"})   # sensors are used when present, not required

    def start(self):
        if self._injected is not None:
            self.driver = self._injected
        elif self.body_motion is not None:
            self.driver = HalMotionDriver(self.body_motion, owns=False)  # the embodiment owns it
        elif self.kind == "serial":
            self.driver = SerialRobotDriver(str(self.ctx.setting("serial_port")),
                                            int(self.ctx.setting("baudrate", 115200)))
        else:
            self.driver = SimulatedRobotDriver()

    def stop(self):
        if self.driver is not None:
            try:
                self.driver.stop()
            except Exception:
                pass
            self.driver.close()

    def health(self):
        if self.driver is None:
            return Health("unavailable", "not started")
        if self.driver.simulated:
            return Health("ok", f"simulated ({self.kind}): no hardware moves")
        return Health("ok", f"{self.kind} driver")

    def skills(self):
        caps = frozenset({"actuator.motion"})
        # Specific phrases only: a bare "stop" would send ordinary chat to the cloud.
        markers = ("move forward", "move back", "go forward", "turn left", "turn right",
                   "robot", "aage badho", "peeche jao", "robot ruko", "how far", "obstacle",
                   "battery")
        return [
            SkillSpec(
                name="robot_move",
                description=(f"Drive the robot forward or backward, at most {self.max_distance:g} cm. "
                             f"It stops early if something is in the way."),
                parameters={"type": "object", "properties": {
                    "direction": {"type": "string", "enum": ["forward", "backward"]},
                    "distance_cm": {"type": "number"}}, "required": ["direction", "distance_cm"]},
                handler=self.move, requires_confirmation=self.confirm, markers=markers,
                capabilities=caps, timeout_s=30,
                describe=lambda a: f"drive {a.get('direction')} {a.get('distance_cm')} cm"),
            SkillSpec(
                name="robot_turn",
                description="Turn the robot in place; positive degrees turn right, negative left.",
                parameters={"type": "object", "properties": {"degrees": {"type": "number"}},
                            "required": ["degrees"]},
                handler=self.turn, requires_confirmation=self.confirm, markers=markers,
                capabilities=caps, timeout_s=30,
                describe=lambda a: f"turn {a.get('degrees')} degrees"),
            SkillSpec(
                name="robot_stop", description="Stop all robot movement immediately.",
                parameters={"type": "object", "properties": {}},
                handler=self.halt, min_status="guest", markers=markers, capabilities=caps,
                timeout_s=5),
            SkillSpec(
                name="robot_status",
                description="Report the robot's driver, position and sensor readings "
                            "(distance ahead, bumper, battery) when it has them.",
                parameters={"type": "object", "properties": {}},
                handler=self.status, min_status="guest", markers=markers,
                capabilities=frozenset(self.manifest.capabilities)),
        ]

    def _driver(self):
        if self.driver is None:
            raise SkillError("the robot driver is not running")
        return self.driver

    def move(self, direction: str, distance_cm: float) -> dict:
        if not 0 < distance_cm <= self.max_distance:
            raise SkillError(f"distance must be between 0 and {self.max_distance:g} cm")
        driver = self._driver()
        result = driver.move(direction, float(distance_cm))
        extra = {}
        if isinstance(result, MoveResult):
            extra = {"moved_cm": result.moved_cm, "blocked": result.blocked}
            if result.reason:
                extra["reason"] = result.reason
        return ok(moved=direction, distance_cm=distance_cm, simulated=driver.simulated,
                  **extra, **driver.pose())

    def turn(self, degrees: float) -> dict:
        if not -360 <= degrees <= 360 or degrees == 0:
            raise SkillError("degrees must be between -360 and 360, and not 0")
        driver = self._driver()
        driver.turn(float(degrees))
        return ok(turned=degrees, simulated=driver.simulated, **driver.pose())

    def halt(self) -> dict:
        driver = self._driver()
        driver.stop()
        return ok(stopped=True, simulated=driver.simulated)

    def _readings(self) -> dict:
        readings = {}
        for role, device in (self.ctx.devices if self.ctx else {}).items():
            if not role.startswith("sensor:"):
                continue
            try:
                r = device.read()
                readings[r.sensor] = {"value": r.value, "unit": r.unit, "ok": r.ok,
                                      "simulated": r.simulated}
            except Exception as exc:
                readings[role.split(":", 1)[1]] = {"ok": False, "error": str(exc)}
        return readings

    def status(self) -> dict:
        driver = self._driver()
        readings = self._readings()
        return ok(driver=self.kind, simulated=driver.simulated, **driver.pose(),
                  **({"sensors": readings} if readings else {}))


PLUGIN_CLASS = RobotPlugin
