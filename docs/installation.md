# Installation

Aegis needs **Python 3.10 or newer** (3.11 recommended) and about 2 GB of
disk for the optional local models. The installers create a virtual
environment in `.venv`, install Aegis in editable mode from `pyproject.toml`,
create `.env` from `.env.example`, and run `aegis doctor`.

## Windows

```bat
install.bat              :: desktop: language detection, voice, dev tools
install.bat --slm        :: + local models (llama-cpp-python)
install.bat --robot      :: + pyserial for a real motor controller
install.bat --local      :: + on-device emotion classifier (torch, several GB)
```

`llama-cpp-python` needs a prebuilt wheel for your Python version or Visual
Studio Build Tools. If `--slm` fails, Aegis still runs without local models.

## Linux, macOS, Raspberry Pi OS

```bash
./install.sh             # language detection, voice, dev tools
./install.sh --slm       # + local models (compiles llama.cpp: slow on a Pi)
./install.sh --no-voice  # headless (no microphone/speaker packages)
./install.sh --robot     # + pyserial
```

For voice on Linux, install the system packages first:
`sudo apt install espeak-ng portaudio19-dev`. The installer names whichever are
missing.

## Local models

```bash
aegis models fetch       # downloads Qwen2.5 0.5B and 1.5B GGUF files into models/ (~1.6 GB)
aegis models bench       # measures load time, RAM and tokens/s on this machine
```

Model files are gitignored. Without them, Aegis uses the cloud model (when a
key is set) or offline replies.

## Manual install (any OS)

```bash
python3.11 -m venv .venv
.venv/bin/python -m pip install -e ".[desktop]"     # or pick extras below
cp .env.example .env
.venv/bin/python -m core.cli doctor
```

| Extra | Installs | Needed for |
|---|---|---|
| *(none)* | pyyaml, requests, google-genai | running Aegis at all |
| `language` | fasttext-wheel, numpy<2 | statistical language detection |
| `voice` | SpeechRecognition, PyAudio, pyttsx3 | desktop microphone and speakers |
| `slm` | llama-cpp-python, psutil | local models |
| `emotion-local` | torch, transformers | on-device emotion classifier |
| `robot` | pyserial | serial motor controller |
| `dev` | pytest | running tests |
| `desktop` | language + voice + dev | what the installers use |

`requirements*.txt` remain for plain `pip install -r`. A test checks they list
nothing that `pyproject.toml` doesn't.

## Verify

```bash
aegis doctor             # settings, packages, models, profiles, plugins, storage, ports
aegis doctor --hardware  # also starts the selected embodiment's devices
python -m pytest         # inside .venv; no network, models or hardware needed
```

## Start and stop

| Command | Starts |
|---|---|
| `aegis start` | the default embodiment (desktop: HTTP bridge + Godot UI) |
| `aegis start --cli` | the same body in the terminal |
| `aegis start -e rover --cli` | the simulated rover |
| `aegis start -e rover --script examples/rover_demo/commands.txt` | headless, scripted |
| `aegis status` / `aegis stop` | shows / stops the running instance |

`run.bat` and `run_ui.bat` (Windows) are shortcuts for `--cli` and the default
UI. Godot is found automatically on Windows, macOS and Linux; otherwise open
`godot_ui/project.godot` yourself.

## Uninstall

Delete `.venv`, `models/`, `logs/` and `.aegis/`. `memory.json` holds
conversation memory; keep it if you want Aegis to remember people.
