#!/usr/bin/env sh
# Run the `aegis` command with the project's virtual environment.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Aegis virtual environment not found. Run ./install.sh first." >&2
  exit 1
fi
exec .venv/bin/python -m core.cli "$@"
