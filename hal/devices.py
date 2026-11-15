"""Real (non-simulated) device implementations.

The desktop voice adapters wrap the existing voice/ modules unchanged:
voice/stt.py (microphone + Google web speech, needs internet) and
voice/tts.py (pyttsx3: SAPI5 on Windows, NSSpeech on macOS, espeak on Linux).
EspeakSpeechOutput calls espeak-ng directly (Raspberry Pi / Linux), and
ConsoleSpeechOutput prints, which works on any OS. SerialMotion drives a
microcontroller over a serial line.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import threading
from typing import Callable

from .interfaces import DeviceInfo, Health, Heard, MoveResult, Spoken


class _Device:
    def __init__(self, name: str, kind: str, detail: str = ""):
        self._info = DeviceInfo(name, kind, simulated=False, detail=detail)

    @property
    def info(self) -> DeviceInfo:
        return self._info

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def health(self) -> Health:
        return Health("ok")


# ------------------------------------------------------------------ speech output

class Pyttsx3SpeechOutput(_Device):
    def __init__(self):
        engine = {"win32": "SAPI5", "darwin": "NSSpeech"}.get(sys.platform, "espeak")
        super().__init__(f"pyttsx3 {engine}", "speech_output", "offline system voices")

    def speak(self, text: str, language: str | None = None) -> Spoken:
        from voice import tts
        tts.speak(text, language=language)
        status = tts.tts_status()
        return Spoken(status.get("status") == "OK", status.get("detail", ""))

    def status(self) -> dict:
        from voice import tts
        return tts.tts_status()

    def health(self) -> Health:
        status = self.status().get("status")
        return Health("unavailable" if status == "UNAVAILABLE" else "ok", self.status().get("detail", ""))


class EspeakSpeechOutput(_Device):
    """espeak-ng (or espeak) via subprocess: offline, light, Linux-friendly."""

    VOICES = {"en": "en", "hi": "hi"}

    def __init__(self, binary: str | None = None, runner: Callable | None = None,
                 voices: dict | None = None):
        self.binary = binary or shutil.which("espeak-ng") or shutil.which("espeak")
        super().__init__(f"{self.binary or 'espeak-ng'}", "speech_output", "offline espeak voices")
        self.runner = runner or subprocess.run
        self.voices = {**self.VOICES, **(voices or {})}
        self._last = {"status": "UNTESTED", "detail": "no speech attempted yet"}

    def speak(self, text: str, language: str | None = None) -> Spoken:
        if not self.binary:
            self._last = {"status": "UNAVAILABLE", "detail": "espeak-ng is not installed"}
            print(f"assistant: {text}")
            return Spoken(False, self._last["detail"])
        voice = self.voices.get((language or "en").lower(), "en")
        try:
            self.runner([self.binary, "-v", voice, text], check=True, timeout=60,
                        capture_output=True)
        except Exception as exc:
            self._last = {"status": "ERROR", "detail": f"espeak failed: {exc}"}
            print(f"assistant: {text}")
            return Spoken(False, self._last["detail"])
        self._last = {"status": "OK", "detail": f"last utterance spoken (voice {voice})"}
        return Spoken(True, self._last["detail"])

    def status(self) -> dict:
        if not self.binary:
            return {"status": "UNAVAILABLE", "detail": "espeak-ng is not installed"}
        return dict(self._last)

    def health(self) -> Health:
        return Health("ok" if self.binary else "unavailable", self.status()["detail"])


class ConsoleSpeechOutput(_Device):
    """Prints replies: the fallback that works on every platform."""

    def __init__(self, stream=None):
        super().__init__("console", "speech_output", "prints instead of speaking")
        self.stream = stream

    def speak(self, text: str, language: str | None = None) -> Spoken:
        print(f"aegis> {text}", file=self.stream or sys.stdout)
        return Spoken(True, "printed")

    def status(self) -> dict:
        return {"status": "OK", "detail": "console output (no audio)"}


def auto_speech_output():
    """Best offline voice for this OS, falling back to the console."""
    if sys.platform.startswith("linux") and (shutil.which("espeak-ng") or shutil.which("espeak")):
        return EspeakSpeechOutput()
    try:
        import pyttsx3  # noqa: F401
        return Pyttsx3SpeechOutput()
    except ImportError:
        return ConsoleSpeechOutput()


# ------------------------------------------------------------------ speech input

class GoogleSpeechInput(_Device):
    """Microphone + Google web speech (voice/stt.py). Needs internet."""

    def __init__(self):
        super().__init__("google-web-speech", "speech_input", "online recognizer")

    def listen(self, language=None, *, on_status=None, on_level=None) -> Heard:
        from voice import stt
        result = stt.listen_detailed(status_callback=on_status, language=stt.stt_locale(language),
                                     level_callback=on_level)
        return Heard(bool(result.ok), result.text or "", result.error, result.error_kind)

    def status(self) -> str:
        from voice import stt
        return stt.microphone_status()

    def health(self) -> Health:
        status = self.status()
        return Health("ok" if status.startswith("microphone ready") else "unavailable", status)


# ------------------------------------------------------------------ motion

class SerialMotion(_Device):
    """Line protocol to a microcontroller (one command per line, reply OK/ERR):

        MOVE <F|B> <cm>     TURN <degrees>     STOP

    The protocol has no odometry or obstacle feedback, so a move reports the
    requested distance as moved unless the firmware answers ERR."""

    def __init__(self, port: str, baudrate: int = 115200, serial_factory=None):
        super().__init__(f"serial:{port}", "motion", f"{port} @ {baudrate} baud")
        self.port, self.baudrate = port, baudrate
        self.serial_factory = serial_factory
        self.conn = None
        self.open = False
        self.lock = threading.Lock()

    def start(self) -> None:
        factory = self.serial_factory
        if factory is None:
            try:
                import serial  # type: ignore
            except ImportError as exc:
                raise RuntimeError("serial motion needs pyserial (pip install pyserial)") from exc
            factory = serial.Serial
        self.conn = factory(self.port, self.baudrate, timeout=2)
        self.open = True

    def stop(self) -> None:
        if self.open:
            try:
                self.halt()
            except Exception:
                pass
            self.open = False
            try:
                self.conn.close()
            except Exception:
                pass

    def _send(self, line: str) -> str:
        if not self.open:
            raise RuntimeError("serial motion is not started")
        with self.lock:
            self.conn.write((line + "\n").encode("ascii"))
            reply = self.conn.readline().decode("ascii", "replace").strip()
        if not reply.startswith("OK"):
            raise RuntimeError(f"robot refused '{line}': {reply or 'no reply'}")
        return reply

    def move(self, direction: str, distance_cm: float) -> MoveResult:
        self._send(f"MOVE {'F' if direction == 'forward' else 'B'} {distance_cm:g}")
        return MoveResult(float(distance_cm), float(distance_cm))

    def turn(self, degrees: float) -> None:
        self._send(f"TURN {degrees:g}")

    def halt(self) -> None:
        self._send("STOP")

    def pose(self) -> dict:
        return {}

    def health(self) -> Health:
        return Health("ok" if self.open else "unavailable", self.info.detail)
