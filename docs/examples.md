# Example projects

Each example lives in [`examples/`](../examples/) and is exercised by
`tests/test_examples.py`, so the code shown here runs. None needs network
access, model files or hardware to try.

| Example | Teaches | Files |
|---|---|---|
| [Hello plugin](#1-hello-plugin-dice-and-coins) | The smallest plugin: manifest, settings, two skills, `SkillError` | `examples/hello_plugin/` |
| [Custom hardware](#2-custom-hardware-a-cpu-temperature-sensor) | A custom device in a profile, plus a plugin using it through capabilities | `examples/custom_hardware/` |
| [Ollama provider](#3-ollama-model-provider) | A custom model runtime selected from config | `examples/ollama_provider/` |
| [Rover demo](#4-simulated-rover-demo) | A scripted, headless session with the simulated rover | `examples/rover_demo/` |

## 1. Hello plugin: dice and coins

[`dice.py`](../examples/hello_plugin/dice.py) offers `roll_dice` and
`flip_coin` to everyone (`min_status="guest"`). An optional `seed` setting
makes results repeatable in tests.

```bash
AEGIS_PLUGINS_DIR=examples/hello_plugin \
AEGIS_PLUGINS_CONFIG=examples/hello_plugin/plugins.yaml  aegis plugins     # dice [enabled]
AEGIS_PLUGINS_DIR=examples/hello_plugin \
AEGIS_PLUGINS_CONFIG=examples/hello_plugin/plugins.yaml  aegis start --cli
```

On Windows, set the two variables in `.env` instead of the command line. The
model calls skills, so in conversation this needs a `GEMINI_API_KEY`. Ask
"roll two dice".

## 2. Custom hardware: a CPU temperature sensor

- [`cpu_temperature.py`](../examples/custom_hardware/cpu_temperature.py) is a
  `Sensor`. It reads a thermal file, psutil, or the Raspberry Pi thermal zone,
  and reports `ok=False` when none exists (common on Windows and macOS).
- [`pi_desk.yaml`](../examples/custom_hardware/pi_desk.yaml) is an embodiment
  that uses it: `type: "cpu_temperature.py:CpuTemperatureSensor"`, resolved
  next to the profile.
- [`plugins/desk_sensors.py`](../examples/custom_hardware/plugins/desk_sensors.py)
  declares `sensor.temperature`, so it receives only temperature sensors. In a
  body without one, it stays off and explains why.

```bash
AEGIS_PLUGINS_DIR=examples/custom_hardware/plugins \
aegis start -e examples/custom_hardware/pi_desk.yaml
```

## 3. Ollama model provider

[`ollama_provider.py`](../examples/ollama_provider/ollama_provider.py) runs
the local models through an [Ollama](https://ollama.com) server instead of
in-process llama.cpp. [`models.ollama.yaml`](../examples/ollama_provider/models.ollama.yaml)
selects it with `runtime:` and maps Aegis's model names to Ollama tags.

```bash
ollama pull qwen2.5:0.5b && ollama pull qwen2.5:1.5b
AEGIS_MODELS_CONFIG=examples/ollama_provider/models.ollama.yaml aegis start --cli
```

This example has been tested against a fake Ollama HTTP API, not a live
Ollama server.

## 4. Simulated rover demo

[`commands.txt`](../examples/rover_demo/commands.txt) introduces the speaker,
then drives, turns and queries the simulated rover.

```bash
aegis start -e rover --script examples/rover_demo/commands.txt
```

Each reply is printed by the simulated speaker. Moving needs a
`GEMINI_API_KEY` (only the cloud model calls tools) and a claimed identity
(the script's first two lines provide it). Without a key, Aegis still answers
every line, and says it can't move.
