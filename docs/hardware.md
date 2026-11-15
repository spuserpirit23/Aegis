# Hardware integration guide

Aegis runs in an **embodiment**: a body described by a YAML profile in
`embodiments/`. The profile picks one implementation for each device slot
(voice in and out, motion, expression, switches, sensors) and a user
interface. The cognitive core never talks to hardware directly. It gets the
body's `self_description` for honest self-talk, and plugins get only the
devices their declared capabilities allow.

```bash
aegis embodiments                 # the profiles and their capabilities
aegis start -e rover --cli        # run one
aegis doctor --hardware           # start the selected body's devices and report their health
```

## Profiles

```yaml
# embodiments/rover.yaml (abridged)
name: rover
ui: cli                                   # cli | bridge | headless
voice:
  input: none                             # google | simulated | none | "module:Factory"
  output: {type: simulated, echo: true}   # auto | pyttsx3 | espeak | console | simulated | none
actuators:
  motion: simulated                       # simulated | serial | none
  # expression: simulated
  # switches: {fan: simulated}
sensors:
  front_distance: sim_distance            # sim_distance | sim_bump | sim_battery | "module:Factory"
  bumper: sim_bump
  battery: sim_battery
world:                                    # used by simulated devices
  room_cm: [400, 300]
  start: {x: 200, y: 60, heading: 0}
  obstacles: [{name: chair, x: 200, y: 180, radius: 25}]
plugins:                                  # merged over plugins/plugins.yaml
  robot: {enabled: true, settings: {confirm_motion: false}}
self_description: >                       # REQUIRED: what Aegis may truthfully say about this body
  A SIMULATED wheeled rover ... nothing physical moves.
settings: {launch_godot: false}
```

### Built-in device types

| Slot | Type | What it is |
|---|---|---|
| `voice.input` | `google` | Microphone + Google web speech (needs internet) |
| | `simulated` | Replays `script: [...]` lines |
| `voice.output` | `auto` | espeak-ng on Linux if installed; else pyttsx3; else console |
| | `pyttsx3`, `espeak`, `console`, `simulated` | As named. `espeak` takes `voices: {hi: hi}` |
| `actuators.motion` | `simulated` | Moves through the simulated world; stops at obstacles |
| | `serial` | `port`, `baudrate`; line protocol `MOVE F 20` / `TURN 90` / `STOP`, reply `OK`/`ERR` |
| `actuators.switches.<name>` | `simulated` | A relay that remembers its state |
| `actuators.expression` | `simulated` | Records expressions |
| `sensors.<name>` | `sim_distance`, `sim_bump`, `sim_battery` | Read from the simulated world |

Every built-in simulated device reports `simulated: true` in its info and
results.

### Capabilities come from devices

An embodiment's capabilities are derived from the devices it actually has:
`voice.input`, `voice.output`, `actuator.motion`, `actuator.switch`,
`actuator.expression` and `sensor.<kind>`. A device that fails to start is
dropped, and so is its capability. Plugins that need a missing capability
stay off and say why, for example "embodiment 'desktop' has no hardware for:
actuator.motion".

### `self_description` is a safety feature

It replaces the persona's default "no body yet" text, so Aegis describes the
body it really has. When you move from simulation to real hardware, or add a
sensor, update it. If the body is simulated, say so explicitly.

## Add your own device

Name a factory instead of a built-in type. It can be `package.module:Factory`
(importable), or `file.py:Factory` resolved relative to the profile's folder.
Aegis calls `Factory(name=<slot name>, config=<the profile keys except type>)`
and checks the returned object implements the slot's interface from
`hal/interfaces.py`. If it doesn't, loading fails with a clear message.

```yaml
sensors:
  cpu:
    type: "cpu_temperature.py:CpuTemperatureSensor"
    path: /sys/class/thermal/thermal_zone0/temp
```

```python
from aegis.hardware import DeviceInfo, Health, Reading

class CpuTemperatureSensor:
    kind = "temperature"                         # capability "sensor.temperature"

    def __init__(self, name: str, config: dict):
        self.path = config.get("path", "/sys/class/thermal/thermal_zone0/temp")
        self._info = DeviceInfo(name, "sensor.temperature", simulated=False)

    @property
    def info(self): return self._info
    def start(self): pass
    def stop(self): pass
    def health(self): return Health("ok")

    def read(self) -> Reading:
        try:
            value = int(open(self.path).read()) / 1000
        except (OSError, ValueError) as exc:
            return Reading(self.info.name, "temperature", None, "C", ok=False, error=str(exc))
        return Reading(self.info.name, "temperature", round(value, 1), "C")
```

The full example, with a plugin that reads the sensor, is in
[`examples/custom_hardware/`](../examples/custom_hardware/).

### Interfaces to implement

| Slot | Protocol | Key methods |
|---|---|---|
| voice input | `SpeechInput` | `listen(language, *, on_status, on_level) -> Heard`, `status()` |
| voice output | `SpeechOutput` | `speak(text, language) -> Spoken`, `status()` |
| motion | `MotionBase` | `move(direction, cm) -> MoveResult`, `turn(deg)`, `halt()`, `pose()` |
| sensor | `Sensor` | `kind`, `read() -> Reading` |
| switch | `Switch` | `set(on)`, `state()` |
| expression | `Expression` | `show(expression, intensity)` |

All of them also need `info`, `start()`, `stop()` and `health()`.

Rules:
- **Lifecycle:** `start()` opens resources; failures raise and the device is
  dropped. `stop()` releases them and must not raise.
- **Motion:** `halt()` means stop moving now. The embodiment calls it before
  shutting down.
- **Honest motion:** report what actually happened. A `MoveResult` with
  `moved_cm` less than requested and `blocked=True` when stopped early. Mark
  simulated hardware `simulated=True`.
- **Honest sensors:** when a sensor can't read, return `Reading(ok=False,
  error=...)`. Never a guessed value.

## From simulation to a real rover

1. Develop and test against `embodiments/rover.yaml` (simulated). Every skill
   and conversation path works there.
2. Copy it to `embodiments/rover_real.yaml`. Set
   `motion: {type: serial, port: /dev/ttyUSB0}`, or your own `MotionBase`
   factory for your controller.
3. Replace simulated sensors with your own `Sensor` factories.
4. Set `voice.input: google` (or your offline recognizer) and
   `voice.output: espeak`.
5. Rewrite `self_description` for the real body.
6. Run `aegis doctor --hardware` with the profile selected, then
   `aegis start -e rover_real --cli`.

Keep real-time control (motor PWM, emergency stops, bump reflexes) on the
microcontroller. Aegis sends high-level commands ("move forward 30 cm") and
should never be the only safety layer.

## User interfaces

| `ui:` | Class | Use |
|---|---|---|
| `cli` | `hal.ui.CliUI` | Type, or press Enter to use the body's microphone |
| `bridge` | `hal.ui.BridgeUI` | HTTP bridge on 127.0.0.1, the built-in web client at `/ui/`, and the Godot face when found; any client can use the [bridge API](core-api.md#bridge-http-api) |
| `headless` | `hal.ui.HeadlessUI` | Lines from `--script FILE` or the simulated microphone; for tests and demos |

A new UI implements `hal.interfaces.UserInterface` (`run(conversation)`,
`stop()`). Today it's selected in code (`hal.ui.make_ui`); a profile hook for
custom UIs isn't implemented yet. For phones and web pages, use the bridge
API: the `mobile` profile does exactly that.
