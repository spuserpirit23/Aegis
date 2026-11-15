"""Running-instance bookkeeping for `aegis start | status | stop`.

A running Aegis writes .aegis/aegis.pid (JSON: pid, embodiment, ui, port,
started_at) and removes it on a clean exit. `aegis stop` asks a bridge
instance to shut down gracefully over its authenticated POST /shutdown;
for a terminal (CLI/headless) instance it sends SIGTERM, which main.py turns
into a normal shutdown (plugins stopped, motion halted, models unloaded).
On Windows, SIGTERM to another process is a hard kill, so prefer the bridge
or typing "exit".
"""
from __future__ import annotations

import json
import os
import signal
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .settings import PROJECT_DIR

STATE_DIR = PROJECT_DIR / ".aegis"
PID_FILE = STATE_DIR / "aegis.pid"
TOKEN_FILE = STATE_DIR / "bridge_token"
BRIDGE_URL = "http://127.0.0.1:{port}"


def write_pid(embodiment: str, ui: str, port: int | None = 8765, path: Path | None = None) -> dict:
    path = path or PID_FILE
    info = {"pid": os.getpid(), "embodiment": embodiment, "ui": ui,
            "port": port if ui == "bridge" else None, "started_at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info), encoding="utf-8")
    return info


def clear_pid(path: Path | None = None) -> None:
    path = path or PID_FILE
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if info.get("pid") == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


def read_pid(path: Path | None = None) -> dict | None:
    path = path or PID_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def process_alive(pid: int) -> bool:
    try:
        import psutil  # type: ignore
        return psutil.pid_exists(pid)
    except ImportError:
        pass
    if sys.platform == "win32":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _bridge(port: int, path: str, method: str = "GET", timeout: float = 3.0) -> dict:
    token = TOKEN_FILE.read_text(encoding="utf-8").strip() if TOKEN_FILE.exists() else ""
    request = urllib.request.Request(BRIDGE_URL.format(port=port) + path, method=method,
                                     headers={"Authorization": f"Bearer {token}",
                                              "Content-Type": "application/json"},
                                     data=b"{}" if method == "POST" else None)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def status(path: Path | None = None) -> dict:
    info = read_pid(path)
    if info is None:
        return {"running": False, "detail": "no running Aegis recorded"}
    alive = process_alive(int(info["pid"]))
    out = {"running": alive, **info}
    if not alive:
        out["detail"] = "stale pid file (process is gone)"
        return out
    if info.get("ui") == "bridge" and info.get("port"):
        try:
            state = _bridge(info["port"], "/state")
            out["bridge"] = {"status": state.get("status"), "user": state.get("user"),
                             "reply_source": state.get("reply_source")}
        except (urllib.error.URLError, OSError, ValueError) as exc:
            out["bridge"] = {"error": str(exc)}
    return out


def stop(path: Path | None = None, timeout_s: float = 15.0) -> tuple[bool, str]:
    path = path or PID_FILE
    info = read_pid(path)
    if info is None:
        return False, "no running Aegis recorded"
    pid = int(info["pid"])
    if not process_alive(pid):
        path.unlink(missing_ok=True)
        return True, "was not running (removed stale pid file)"
    how = "signal"
    if info.get("ui") == "bridge" and info.get("port"):
        try:
            _bridge(info["port"], "/shutdown", method="POST")
            how = "bridge"
        except (urllib.error.URLError, OSError, ValueError):
            how = "signal"
    if how == "signal":
        os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not process_alive(pid):
            path.unlink(missing_ok=True)
            return True, f"stopped (via {how})"
        time.sleep(0.25)
    return False, f"still running after {timeout_s:.0f}s (pid {pid})"
