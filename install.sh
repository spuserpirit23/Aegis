#!/usr/bin/env bash
# Aegis installer for Linux, macOS and Raspberry Pi OS.
#
#   ./install.sh              core + language + voice + dev tools
#   ./install.sh --slm        also local models (compiles llama.cpp; slow on a Pi)
#   ./install.sh --robot      also pyserial for a real rover's motor controller
#   ./install.sh --no-voice   skip microphone/speaker packages (headless rover)
#
# Creates .venv, installs Aegis editable with the chosen extras, creates .env
# from .env.example if missing, then runs `aegis doctor`.
set -euo pipefail
cd "$(dirname "$0")"

extras="language,dev"
voice=1
for arg in "$@"; do
  case "$arg" in
    --slm) extras="$extras,slm" ;;
    --robot) extras="$extras,robot" ;;
    --local-emotion) extras="$extras,emotion-local" ;;
    --no-voice) voice=0 ;;
    -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done
[ "$voice" = 1 ] && extras="$extras,voice"

PY=""
for candidate in python3.11 python3.12 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1 &&
     "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
    PY="$candidate"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10+ not found. Install python3.11 (e.g. sudo apt install python3.11 python3.11-venv)." >&2
  exit 1
fi

if [ "$voice" = 1 ] && [ "$(uname)" = "Linux" ]; then
  missing=""
  command -v espeak-ng >/dev/null 2>&1 || missing="$missing espeak-ng"
  [ -e /usr/include/portaudio.h ] || missing="$missing portaudio19-dev"
  if [ -n "$missing" ]; then
    echo "Voice needs system packages:$missing"
    echo "  sudo apt install$missing"
    echo "(continuing; PyAudio fails to build without portaudio19-dev)"
  fi
fi

if [ ! -x .venv/bin/python ]; then
  echo "Creating virtual environment with $PY ..."
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[${extras}]"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example: add GEMINI_API_KEY for cloud replies (optional)."
fi

echo
.venv/bin/python -m core.cli doctor || true
echo
echo "Installed. Start with:  ./aegis.sh start            (desktop: bridge + Godot UI)"
echo "                        ./aegis.sh start -e rover --cli   (simulated rover in the terminal)"
echo "Local models: ./aegis.sh models fetch   (after installing with --slm)"
