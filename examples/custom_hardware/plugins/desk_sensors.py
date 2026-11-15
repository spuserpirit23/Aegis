"""Example plugin that uses embodiment hardware: report temperature sensors.

It declares the capability "sensor.temperature", so:
  - the registry hands it only the embodiment's temperature sensors
    (ctx.devices, keyed "sensor:<name>"), nothing else;
  - in a body without a temperature sensor it stays off, with the reason
    "embodiment '...' has no hardware for: sensor.temperature".
"""
from __future__ import annotations

from aegis.plugins import Plugin, PluginManifest, SkillError, SkillSpec, ok


class DeskSensorsPlugin(Plugin):
    manifest = PluginManifest(
        name="desk_sensors", version="1.0.0", api_version="1.0",
        description="Read the body's temperature sensors.",
        capabilities=frozenset({"sensor.temperature"}),
    )

    def skills(self):
        return [SkillSpec(
            name="read_temperatures",
            description="Read every temperature sensor on this body, in degrees Celsius.",
            parameters={"type": "object", "properties": {}},
            handler=self.read_all,
            min_status="guest",
            markers=("temperature", "how hot", "cpu temp"),
            capabilities=frozenset({"sensor.temperature"}),
        )]

    def read_all(self) -> dict:
        sensors = {role: dev for role, dev in self.ctx.devices.items() if role.startswith("sensor:")}
        if not sensors:
            raise SkillError("this body has no temperature sensors")
        readings = {}
        for role, device in sensors.items():
            r = device.read()
            readings[r.sensor] = ({"celsius": r.value} if r.ok else {"error": r.error})
        return ok(readings=readings)


PLUGIN_CLASS = DeskSensorsPlugin
