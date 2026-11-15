try:
    import speech_recognition as sr
except ImportError:  # pragma: no cover - exercised when the dependency is absent
    sr = None

import array
import math
import os
import sys
import threading
from dataclasses import dataclass
from queue import Empty, Queue

_recognizer = sr.Recognizer() if sr is not None else None
_TRANSCRIPTION_TIMEOUT_SECONDS = 50

# How long listen() waits for speech to start, and the longest phrase it records.
LISTEN_TIMEOUT_SECONDS = 6
PHRASE_TIME_LIMIT_SECONDS = 15

# Reply language (ISO 639-1) -> Google speech locale.
_STT_LOCALES = {"en": "en-US", "hi": "hi-IN"}
DEFAULT_STT_LOCALE = "en-US"

# Input level reported to the UI: dBFS mapped linearly from this floor to 0 dB.
_LEVEL_FLOOR_DB = -60.0

# PortAudio is not thread-safe: two PyAudio instances initialising at once
# (a device probe racing a capture) can crash the process. Every PyAudio user
# in this module holds this lock.
_PORTAUDIO_LOCK = threading.Lock()
_CAPTURE_LOCK_WAIT_SECONDS = 5.0
IN_USE_STATUS = "microphone ready: in use by Aegis (capturing)"


def stt_locale(language: str | None) -> str:
    """Speech-recognition locale for the conversation's language.

    AEGIS_STT_LANGUAGE (e.g. "hi-IN") overrides it — useful when the first
    thing you say is Hindi, before any conversation language is known."""
    override = os.environ.get("AEGIS_STT_LANGUAGE")
    if override:
        return override
    return _STT_LOCALES.get((language or "").lower(), DEFAULT_STT_LOCALE)


def microphone_status() -> str:
    if sr is None:
        return "speech recognition unavailable; run Aegis with .venv\\Scripts\\python.exe"
    # Never wait on a capture in progress: it holds the device, which is
    # itself proof the microphone works.
    if not _PORTAUDIO_LOCK.acquire(blocking=False):
        return IN_USE_STATUS
    try:
        names = sr.Microphone.list_microphone_names()
        if not names:
            return "no microphones detected"
        return f"microphone ready: {len(names)} device(s); default input will be used"
    except OSError as exc:
        return f"microphone check failed: {exc}"
    finally:
        _PORTAUDIO_LOCK.release()


def rms_level(buffer: bytes, sample_width: int = 2) -> tuple[float, float]:
    """(RMS amplitude, normalised 0..1 level) of a little-endian PCM chunk.

    Only 16-bit audio is measured (what speech_recognition records); other
    widths report silence rather than guess."""
    if sample_width != 2 or len(buffer) < 2:
        return 0.0, 0.0
    samples = array.array("h")
    samples.frombytes(buffer[: len(buffer) - len(buffer) % 2])
    if sys.byteorder != "little":
        samples.byteswap()
    if not samples:
        return 0.0, 0.0
    rms = math.sqrt(sum(s * s for s in samples) / len(samples))
    if rms <= 0:
        return 0.0, 0.0
    db = 20.0 * math.log10(rms / 32768.0)
    level = (db - _LEVEL_FLOOR_DB) / -_LEVEL_FLOOR_DB
    return rms, min(1.0, max(0.0, level))


class _MeteredStream:
    """Wraps a microphone stream and reports the level of every chunk read.

    speech_recognition's Recognizer.listen() reads ``source.stream`` chunk by
    chunk; wrapping it gives a real input meter without a second capture."""

    def __init__(self, stream, sample_width: int, on_level, threshold_fn):
        self._stream = stream
        self._sample_width = sample_width
        self._on_level = on_level
        self._threshold_fn = threshold_fn

    def read(self, size):
        buffer = self._stream.read(size)
        try:
            rms, level = rms_level(buffer, self._sample_width)
            self._on_level(level, rms > self._threshold_fn())
        except Exception:  # metering must never break capture
            pass
        return buffer

    def __getattr__(self, name):
        return getattr(self._stream, name)


@dataclass
class ListenResult:
    """Outcome of one capture. ``error_kind`` is None on success, else one of
    unavailable | mic_unavailable | timeout | no_speech | service_error |
    service_timeout."""

    text: str | None = None
    error_kind: str | None = None
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.text)


def listen_detailed(status_callback=None, language: str = DEFAULT_STT_LOCALE,
                    level_callback=None) -> ListenResult:
    """Capture one phrase and transcribe it.

    ``status_callback(status)`` receives listening / transcribing / timeout /
    error. ``level_callback(level, speech)`` receives the measured input level
    (0..1) of each audio chunk and whether it is above the recogniser's
    speech threshold."""
    if sr is None or _recognizer is None:
        return ListenResult(error_kind="unavailable", error=microphone_status())

    # A device probe holds the lock only briefly; wait for it rather than race
    # it. The lock covers device access only, not the network transcription.
    if not _PORTAUDIO_LOCK.acquire(timeout=_CAPTURE_LOCK_WAIT_SECONDS):
        return ListenResult(error_kind="mic_unavailable", error="Microphone is busy; try again")
    try:
        audio, failure = _capture(status_callback, level_callback)
    finally:
        _PORTAUDIO_LOCK.release()
    if failure is not None:
        return failure
    return _transcribe(audio, status_callback, language)


def _capture(status_callback, level_callback):
    """(audio, None) on success, (None, ListenResult) on failure. Caller holds
    _PORTAUDIO_LOCK."""
    try:
        with sr.Microphone() as source:
            _recognizer.adjust_for_ambient_noise(source, duration=0.5)
            if level_callback is not None and getattr(source, "stream", None) is not None:
                source.stream = _MeteredStream(
                    source.stream, getattr(source, "SAMPLE_WIDTH", 2), level_callback,
                    lambda: _recognizer.energy_threshold)
            print("listening... (speak now)")
            if status_callback:
                status_callback("listening")
            try:
                audio = _recognizer.listen(source, timeout=LISTEN_TIMEOUT_SECONDS,
                                           phrase_time_limit=PHRASE_TIME_LIMIT_SECONDS)
            except sr.WaitTimeoutError:
                print("didn't hear anything.")
                if status_callback:
                    status_callback("timeout")
                return None, ListenResult(error_kind="timeout",
                                          error=f"Didn't hear anything for {LISTEN_TIMEOUT_SECONDS}s")
    except (AttributeError, OSError) as exc:
        print(f"microphone unavailable: {exc}")
        if status_callback:
            status_callback("error")
        return None, ListenResult(error_kind="mic_unavailable", error=f"Microphone unavailable: {exc}")
    return audio, None


def _transcribe(audio, status_callback, language) -> ListenResult:
    if status_callback:
        status_callback("transcribing")

    # SpeechRecognition does not expose a request timeout for recognize_google.
    # Keep a stalled network request from leaving the UI in transcribing state.
    result_queue = Queue(maxsize=1)
    recognizer = _recognizer
    recognize_google = getattr(recognizer, "recognize_google")

    def transcribe() -> None:
        try:
            result_queue.put(("text", recognize_google(audio, language=language)))
        except Exception as exc:
            if type(exc).__name__ == "UnknownValueError":
                result_queue.put(("empty", None))
            elif type(exc).__name__ == "RequestError":
                result_queue.put(("error", f"Speech recognition service error: {exc}"))
            else:
                result_queue.put(("error", f"Speech recognition failed: {exc}"))

    threading.Thread(target=transcribe, daemon=True).start()
    try:
        result_type, result = result_queue.get(timeout=_TRANSCRIPTION_TIMEOUT_SECONDS)
    except Empty:
        print("speech recognition timed out; check your internet connection and try again.")
        return ListenResult(error_kind="service_timeout",
                            error="Speech recognition timed out; check your internet connection")

    if result_type == "empty":
        print("couldn't understand that — try again.")
        return ListenResult(error_kind="no_speech", error="Couldn't make out any words")
    if result_type == "error":
        print(result)
        return ListenResult(error_kind="service_error", error=result)
    return ListenResult(text=result)


def listen(status_callback=None, language: str = DEFAULT_STT_LOCALE) -> str | None:
    """Transcribed text, or None on any failure (see listen_detailed for why)."""
    result = listen_detailed(status_callback=status_callback, language=language)
    if result.error_kind == "unavailable":
        print(result.error + "; type a message instead.")
    return result.text
