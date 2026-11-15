# Troubleshooting

Start with **`aegis doctor`**. It checks settings, packages, model files,
embodiment profiles, plugins, storage, the bridge port and free resources,
and prints a fix for each problem. `aegis doctor --hardware` also starts the
selected body's devices. `aegis doctor --report report.json` writes a report
with secrets masked and no conversation data, suitable for a bug report.

Logs: `aegis logs` (application, `logs/aegis.log`) and `logs/audit.jsonl`
(security events: identity, confirmations, permission denials).

## Starting

| Symptom | Cause | Fix |
|---|---|---|
| `Configuration error: ...` and Aegis exits | An invalid value in the environment, `.env` or `aegis.yaml` | `aegis config` shows each value and where it came from; fix the named one |
| `aegis.yaml must not hold secrets` | An API key or token in `aegis.yaml` | Move it to `.env` |
| `Can't load embodiment: no embodiment profile 'x'` | Typo, or a missing file | `aegis embodiments`; use a name from the list or a path to a `.yaml` |
| `Could not start the Aegis bridge on 127.0.0.1:8765` | Another Aegis (or program) holds the port | `aegis status` / `aegis stop`; doctor shows what's using the port |
| `ModuleNotFoundError: No module named 'google'` | Core dependencies missing | `pip install -e .` in `.venv`, or re-run the installer |
| Godot UI doesn't open | Godot not found in PATH or the usual folders | Open `godot_ui/project.godot` in Godot yourself; the bridge prints when it's waiting |
| `aegis stop` says "still running" | A terminal instance on Windows, or a busy turn | Type `exit` in its terminal, or wait for the reply; on Windows SIGTERM is a hard stop |
| The web UI at `/ui/` says "BRIDGE TOKEN NEEDED" | The page was opened without the link Aegis prints | Use the printed `.../ui/#token=...` link, or paste the token from `.aegis/bridge_token` |

## Replies

| Symptom | Cause | Fix |
|---|---|---|
| "I'm offline right now..." for everything | No cloud key, and local models unusable | `aegis doctor`: add `GEMINI_API_KEY`, or install `--slm` and run `aegis models fetch` |
| `[models] no local model usable: {...: 'runtime not installed'}` | llama-cpp-python missing | `install.bat --slm` / `./install.sh --slm` |
| `... 'model file missing'` | GGUF files not downloaded | `aegis models fetch` |
| Local replies very slow on a Pi | The 1.5B model on a small CPU | Measure with `aegis models bench`; lower `max_tokens` or `n_ctx` in `generation/models.yaml` |
| Hinglish question answered in Devanagari, then the offline message | The small model replied in the wrong script; the reply check rejected it | Known limit of the 1.5B model; a cloud key gives better Hindi/Hinglish |
| Aegis talks about tools but never uses them offline | Only the cloud model calls skills | Add a `GEMINI_API_KEY`, or accept talk-only mode offline |
| Weather in Hindi script isn't treated as a weather question | (fixed) Devanagari vowel signs split words in routing | Update to the current code |

## Plugins

| Symptom | Cause | Fix |
|---|---|---|
| A plugin isn't listed by `aegis plugins` | Wrong folder, a name starting with `_`, or no `PLUGIN_CLASS` | Check `AEGIS_PLUGINS_DIR` and the module's last line |
| `rejected: import failed: ...` | The module raised on import | Run `python path/to/plugin.py` to see the error |
| `failed: configure failed: ... environment variable X is not set` | A secret is missing | Add it to `.env` (`.env.example` lists built-in plugin secrets) |
| `disabled: capability denied: network` | `offline: true` or `denied_capabilities` in `plugins.yaml` | Change the config, or keep it off on purpose |
| `disabled: embodiment '...' has no hardware for: actuator.motion` | The body lacks that device | Use a profile that has it (e.g. `-e rover`) |
| The model gets "paused after repeated failures" | 3 consecutive failures benched the plugin | `aegis logs` shows the errors; it retries after `cooldown_s` |
| "requires a claimed identity" | The speaker is a guest | Introduce yourself ("my name is ...", then "yes") or verify |
| Web search: "DuckDuckGo declined the automated request (HTTP 202)" | DuckDuckGo refuses many automated clients | Use `provider: searxng` with your own SearXNG instance |
| Spotify: "no active Spotify device" / "needs Spotify Premium" | Spotify Web API requirements | Open Spotify on a device; playback control requires Premium |

## Voice and hardware

| Symptom | Cause | Fix |
|---|---|---|
| Microphone works but nothing is recognized | Google web speech needs internet | Check connectivity; offline speech input isn't built in yet |
| `no installed speech voice for language 'hi'` | Windows has no Hindi voice installed | Settings → Time & language → Speech → add Hindi |
| No speech on Linux | espeak-ng not installed | `sudo apt install espeak-ng` |
| PyAudio fails to install on Linux | PortAudio headers missing | `sudo apt install portaudio19-dev`, then re-run the installer |
| `[hal] motion (serial:...) failed to start` | Wrong port, no permission, or pyserial missing | Check the port; `sudo usermod -aG dialout $USER`; install with `--robot` |
| Rover says it moved but nothing moved | It's the simulated rover | Results say `simulated: true`; see [Hardware](hardware.md#from-simulation-to-a-real-rover) |

## Tests

| Symptom | Cause | Fix |
|---|---|---|
| A few tests skipped | Opt-in real-model tests | `AEGIS_TEST_GGUF=models/qwen2.5-0.5b-instruct-q4_k_m.gguf pytest tests/test_local_real_model.py` |
| The suite takes minutes instead of about 30 s | Something loading a real model or hitting the network | `pytest --durations=10`; tests must use fakes (see `tests/conftest.py`) |
| `test_generated_examples_are_up_to_date` fails | A setting was added without regenerating the examples | `aegis env-example --write` and `--write --yaml`; update `docs/configuration.md` |
