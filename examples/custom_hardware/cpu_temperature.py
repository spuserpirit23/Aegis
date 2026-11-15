"""Example custom device: the host computer's CPU temperature as a Sensor.

An embodiment profile uses it by naming its factory:

    sensors:
      cpu:
        type: "cpu_temperature.py:CpuTemperatureSensor"   # relative to the profile
        path: /sys/class/thermal/thermal_zone0/temp       # optional

Aegis calls CpuTemperatureSensor(name="cpu", config={...profile keys}) and
checks the result implements hal.interfaces.Sensor. Sources tried in order:
the configured `path`, psutil (Linux), the Raspberry Pi thermal zone. On
Windows and macOS none usually exist; the sensor then reports ok=False with
the reason instead of inventing a value.
"""
from __future__ import annotations

from pathlib import Path

from aegis.hardware import DeviceInfo, Health, Reading

PI_THERMAL_ZONE = "/sys/class/thermal/thermal_zone0/temp"


class CpuTemperatureSensor:
    kind = "temperature"                       # -> capability "sensor.temperature"

    def __init__(self, name: str, config: dict):
        self.path = config.get("path") or PI_THERMAL_ZONE
        self._info = DeviceInfo(name, "sensor.temperature", simulated=False,
                                detail="host CPU temperature")

    @property
    def info(self) -> DeviceInfo:
        return self._info

    def start(self) -> None:                   # nothing to open
        pass

    def stop(self) -> None:
        pass

    def _celsius(self) -> float | None:
        path = Path(self.path)
        if path.exists():
            raw = path.read_text().strip()
            value = float(raw)
            return value / 1000 if value > 1000 else value   # thermal zones report milli-degrees
        try:
            import psutil  # type: ignore
            for entries in (getattr(psutil, "sensors_temperatures", lambda: {})() or {}).values():
                if entries:
                    return float(entries[0].current)
        except ImportError:
            pass
        return None

    def read(self) -> Reading:
        try:
            value = self._celsius()
        except (OSError, ValueError) as exc:
            return Reading(self.info.name, "temperature", None, "C", ok=False, error=str(exc))
        if value is None:
            return Reading(self.info.name, "temperature", None, "C", ok=False,
                           error="no CPU temperature source on this computer")
        return Reading(self.info.name, "temperature", round(value, 1), "C")

    def health(self) -> Health:
        reading = self.read()
        return Health("ok" if reading.ok else "unavailable", reading.error or f"{reading.value} C")
