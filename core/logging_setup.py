"""Application logging: a rotating file under logs/, warnings on the console.

Modules log through the standard `logging` module under the "aegis" logger
tree (aegis.plugins, aegis.hal, ...). The file keeps AEGIS_LOG_LEVEL and
above; the terminal shows only warnings and errors so conversations stay
readable. Never log secrets or conversation text at INFO or above.
"""
from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"
_HANDLER_TAG = "_aegis_handler"


def configure_logging(level: str = "INFO", log_file: Path | None = None,
                      console_level: str = "WARNING") -> Path | None:
    """Idempotent: re-running replaces Aegis's handlers, never stacks them.
    Returns the log file path in use (None when file logging is off)."""
    root = logging.getLogger()
    for handler in [h for h in root.handlers if getattr(h, _HANDLER_TAG, False)]:
        root.removeHandler(handler)
        handler.close()
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    root.setLevel(min(numeric, getattr(logging, console_level)))

    console = logging.StreamHandler()
    console.setLevel(getattr(logging, console_level))
    console.setFormatter(logging.Formatter("[%(name)s] %(levelname)s: %(message)s"))
    setattr(console, _HANDLER_TAG, True)
    root.addHandler(console)

    used = None
    if log_file is not None:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000,
                                                           backupCount=3, encoding="utf-8")
        except OSError as exc:
            logging.getLogger("aegis").warning("file logging disabled: %s", exc)
        else:
            handler.setLevel(numeric)
            handler.setFormatter(logging.Formatter(FORMAT))
            setattr(handler, _HANDLER_TAG, True)
            root.addHandler(handler)
            used = log_file
    logging.captureWarnings(True)
    return used


def log_file_from(settings) -> Path | None:
    value = str(settings.get("log_file") or "").strip()
    if value.lower() in ("", "off", "none", "false", "0"):
        return None
    return settings.resolve_path("log_file")
