"""
Text-to-speech: spoken replies via Windows' built-in SAPI5 voices.

Uses pyttsx3, which wraps SAPI5 on Windows -- fully offline, no API
key, no network round-trip. This means voice *output* keeps working
even if your internet connection is spotty; only the LLM call and STT
step actually need network access.
"""

try:
    import pyttsx3
except ImportError:  # pragma: no cover - exercised when the dependency is absent
    pyttsx3 = None

# Outcome of the most recent speak() call, reported by the bridge instead of
# a hardcoded "ONLINE".
_last_status = {"status": "UNTESTED", "detail": "no speech attempted yet"}
if pyttsx3 is None:
    _last_status = {"status": "UNAVAILABLE", "detail": "pyttsx3 is not installed"}


def tts_status() -> dict:
    return dict(_last_status)


def _record(status: str, detail: str) -> None:
    global _last_status
    _last_status = {"status": status, "detail": detail}


def _create_engine():
    if pyttsx3 is None:
        return None

    try:
        engine = pyttsx3.init()
        engine.setProperty("rate", 175)
        return engine
    except Exception as exc:  # pragma: no cover - depends on OS/driver availability
        print(f"speech output unavailable: {exc}")
        _record("UNAVAILABLE", f"engine init failed: {exc}")
        return None


# Substrings that identify an installed SAPI5 voice for a language, matched
# against the voice's id, name and language tags (case-insensitive).
_VOICE_HINTS = {
    "en": ("english", "en-us", "en-gb", "en-in", "en_us", "en_gb", "en_in"),
    "hi": ("hindi", "hi-in", "hi_in", "kalpana", "hemant"),
}


def _voice_text(voice) -> str:
    parts = [str(getattr(voice, "id", "") or ""), str(getattr(voice, "name", "") or "")]
    for lang in getattr(voice, "languages", None) or []:
        parts.append(lang.decode("utf-8", "ignore") if isinstance(lang, bytes) else str(lang))
    return " ".join(parts).lower()


def select_voice(engine, language: str | None) -> bool:
    """Switch ``engine`` to an installed voice for ``language``.

    Returns False only when a non-English language has no voice: an English
    voice reading Devanagari says nothing useful. English keeps the system
    default voice if no explicitly English voice is found."""
    if not language:
        return True
    language = language.lower()
    hints = _VOICE_HINTS.get(language, (f"{language}-", f"{language}_"))
    try:
        voices = list(engine.getProperty("voices") or [])
    except Exception:
        voices = []
    for voice in voices:
        if any(hint in _voice_text(voice) for hint in hints):
            engine.setProperty("voice", voice.id)
            return True
    return language == "en"


def speak(text: str, language: str | None = None):
    if not text:
        return

    engine = _create_engine()
    if engine is None:
        print(f"assistant: {text}")
        return

    if not select_voice(engine, language):
        print(f"assistant: {text}")
        _record("NO_VOICE", f"no installed speech voice for language '{language}'; "
                            f"install the Windows speech pack for it")
        try:
            engine.stop()
        except Exception:
            pass
        return

    try:
        engine.say(text)
        engine.runAndWait()
        _record("OK", "last utterance spoken")
    except Exception as exc:  # pragma: no cover - depends on OS/driver availability
        print(f"speech output failed: {exc}")
        _record("ERROR", f"speech output failed: {exc}")
    finally:
        try:
            engine.stop()
        except Exception:
            pass
