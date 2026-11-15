"""User interfaces: how people reach the cognitive core on a given body.

    CliUI       keyboard, plus the embodiment's microphone on Enter
    HeadlessUI  scripted lines or a simulated microphone; for simulation and tests
    BridgeUI    the loopback HTTP bridge, plus the Godot face when found

Each takes a Conversation (the Planner) and the Embodiment, and speaks
replies through the embodiment's speech output. None of them knows which
devices are real or simulated.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Iterable

from .devices import ConsoleSpeechOutput
from .embodiment import Embodiment
from .interfaces import Conversation

PROJECT_DIR = Path(__file__).resolve().parent.parent


def _speak(embodiment: Embodiment, text: str, language: str | None) -> None:
    if embodiment.speech_out is not None:
        embodiment.speech_out.speak(text, language)


class CliUI:
    name = "cli"

    def __init__(self, embodiment: Embodiment, input_fn=input):
        self.embodiment = embodiment
        self.input_fn = input_fn
        self._stop = False

    def run(self, conversation: Conversation) -> None:
        mic = self.embodiment.speech_in
        print(f"Aegis online ({self.embodiment.name}).")
        print(mic.status() if mic else "No microphone in this embodiment: type to talk.")
        print("Press Enter to talk, or type a message. Type 'exit' to quit.\n"
              if mic else "Type a message. Type 'exit' to quit.\n")
        prints_itself = isinstance(self.embodiment.speech_out, ConsoleSpeechOutput)
        while not self._stop:
            try:
                typed = self.input_fn("[Enter]=talk> " if mic else "you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nshutting down.")
                break
            if typed.lower() in ("exit", "quit"):
                print("shutting down.")
                break
            if typed:
                text = typed
            elif mic is not None:
                heard = mic.listen(conversation.last_language)
                if not heard.ok:
                    print(f"(didn't catch that: {heard.error})")
                    continue
                text = heard.text
                print(f"you said: {text}")
            else:
                continue
            reply = conversation.respond(text)
            if not prints_itself:
                print(f"aegis> {reply}\n")
            _speak(self.embodiment, reply, conversation.last_language)

    def stop(self) -> None:
        self._stop = True


class HeadlessUI:
    """Runs scripted lines (or the simulated microphone) with no terminal."""

    name = "headless"

    def __init__(self, embodiment: Embodiment, lines: Iterable[str] | None = None):
        self.embodiment = embodiment
        self.lines = lines
        self.transcript: list[tuple[str, str]] = []
        self._stop = False

    def _inputs(self):
        if self.lines is not None:
            yield from self.lines
            return
        mic = self.embodiment.speech_in
        while mic is not None:
            heard = mic.listen()
            if not heard.ok:
                return
            yield heard.text

    def run(self, conversation: Conversation) -> None:
        for line in self._inputs():
            if self._stop:
                break
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            reply = conversation.respond(line)
            self.transcript.append((line, reply))
            _speak(self.embodiment, reply, conversation.last_language)

    def stop(self) -> None:
        self._stop = True


class BridgeUI:
    name = "bridge"

    def __init__(self, embodiment: Embodiment):
        self.embodiment = embodiment
        self.server = None

    def run(self, conversation: Conversation) -> None:
        from aegis_bridge import create_server

        try:
            self.server = create_server(conversation, embodiment=self.embodiment)
        except OSError as exc:
            print(f"Could not start the Aegis bridge on 127.0.0.1:8765 ({exc}). "
                  "Is another Aegis instance already running?")
            sys.exit(1)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        bridge = self.server.bridge
        print(f"Aegis bridge online at http://127.0.0.1:{bridge.port} ({self.embodiment.name})")
        # The token rides in the URL fragment, which browsers never send over
        # the network; this console is as local as .aegis/bridge_token itself.
        print(f"Web UI:              http://127.0.0.1:{bridge.port}/ui/#token={bridge.token}")

        godot = find_godot() if self.embodiment.settings.get("launch_godot", True) else None
        stop_event = self.server.bridge.shutdown_requested
        process = None
        try:
            if godot is None:
                print("Godot UI not launched (not found, or disabled for this embodiment): "
                      "use the Web UI link above, or open godot_ui/project.godot manually. "
                      "Stop with Ctrl+C or `aegis stop`.")
            else:
                # The UI authenticates to the bridge with this per-launch token.
                env = {**os.environ, "AEGIS_BRIDGE_TOKEN": self.server.bridge.token}
                process = subprocess.Popen([godot, "--audio-driver", "Dummy",
                                            "--path", str(PROJECT_DIR / "godot_ui")], env=env)
            # Run until the Godot window closes, `aegis stop` asks, or Ctrl+C.
            while thread.is_alive() and not stop_event.wait(0.5):
                if process is not None and process.poll() is not None:
                    break
        except KeyboardInterrupt:
            pass
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
            self.stop()

    def stop(self) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


def make_ui(embodiment: Embodiment, lines: Iterable[str] | None = None):
    if embodiment.ui == "bridge":
        return BridgeUI(embodiment)
    if embodiment.ui == "headless" or lines is not None:
        return HeadlessUI(embodiment, lines)
    return CliUI(embodiment)


def find_godot() -> str | None:
    """Godot 4 on Windows, macOS or Linux; None if not found."""
    found = shutil.which("godot") or shutil.which("godot4")
    if found:
        return found
    home = Path.home()
    candidates = [
        home / "AppData/Local/Godot/godot.exe",
        home / "AppData/Local/Programs/Godot/godot.exe",
        Path("C:/Program Files/Godot/godot.exe"),
        Path("C:/Program Files (x86)/Godot/godot.exe"),
        Path("/Applications/Godot.app/Contents/MacOS/Godot"),
        home / "Applications/Godot.app/Contents/MacOS/Godot",
        Path("/usr/bin/godot4"), Path("/usr/local/bin/godot4"), home / ".local/bin/godot",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    downloads = home / "Downloads"
    patterns = ["Godot_v4.7*.exe/Godot_v4.7*_win64.exe", "Godot_v4*.exe/Godot_v4*_win64.exe",
                "Godot_v4*.exe/Godot_v4*.exe", "Godot_v4*.exe", "Godot*.exe",
                "Godot_v4*_linux*.x86_64", "Godot_v4*_linux*.arm64"]
    for pattern in patterns:
        for match in sorted(downloads.glob(pattern), reverse=True):
            if match.is_file():
                return str(match)
    return None
