"""
Language detection — always local, always cheap.

Layered, deterministic, zero LLM calls:

1. Script: text that is mostly Devanagari is Hindi (when Hindi is supported).
   Statistical detectors are unreliable here on short input — fasttext labels
   "नमस्ते" as Marathi.
2. Romanized Hindi: Latin-script Hindi ("aap kaise ho") is recognised by a
   small marker-word list. fasttext calls these English or Italian.
3. Statistical: fasttext's lid.176 model if available, else langdetect.
4. Low confidence (short strings like "ok", "hello", emoji): keep the
   conversation's previous language if known, otherwise the default.
"""

import os
import re
from dataclasses import dataclass
from typing import Iterable, Optional


@dataclass
class LanguageResult:
    code: str          # ISO 639-1, e.g. "en", "hi"
    confidence: float  # 0.0-1.0
    raw_backend: str   # which layer produced this, for debugging
    confident: bool = True   # False when ``code`` is a default/carried-over guess
    script: str = "latin"    # "latin" | "devanagari" | "other"


_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]")
_LETTER = re.compile(r"[^\W\d_]")
_WORD = re.compile(r"[a-z']+")

# Distinctive romanized-Hindi words. Deliberately excludes words that are
# common in English ("hi", "to", "me", "the") and very short ambiguous ones.
_ROMAN_HINDI_MARKERS = frozenset({
    "hai", "hain", "kya", "kyun", "kyon", "kaise", "kaisa", "kaisi", "aap",
    "tum", "tera", "mera", "meri", "mere", "mujhe", "humko", "nahi",
    "nahin", "haan", "accha", "acha", "achha", "theek", "thik", "kahan",
    "kab", "kaun", "namaste", "namaskar", "shukriya", "dhanyavaad",
    "dhanyawad", "bahut", "bhi", "kuch", "abhi", "karo", "karna", "raha",
    "rahi", "rahe", "hoon", "batao", "bolo", "chalo", "yaar", "alvida",
    "phir", "milenge", "haal", "mausam", "aaj", "naam", "matlab",
    "samajh", "sakte", "sakta", "chahiye",
})


_SHORT_TEXT_SWITCH_CONFIDENCE = 0.9


def _script_of(text: str) -> str:
    letters = _LETTER.findall(text)
    if not letters:
        return "other"
    deva = len(_DEVANAGARI.findall(text))
    latin = len(_LATIN.findall(text))
    if deva >= max(1, latin):
        return "devanagari"
    if latin >= len(letters) / 2:
        return "latin"
    return "other"


def _romanized_hindi_score(text: str) -> tuple[int, int]:
    words = _WORD.findall(text.lower())
    return sum(1 for w in words if w in _ROMAN_HINDI_MARKERS), len(words)


class LanguageDetector:
    """
    Detects the language of a text string. Falls back gracefully if the
    preferred backend isn't installed, and falls back again to the previous
    or default language if detection confidence is too low to trust.
    """

    def __init__(self, default_lang: str = "en", min_confidence: float = 0.5,
                 supported: Optional[Iterable[str]] = None):
        self.default_lang = default_lang
        self.min_confidence = min_confidence
        self.supported = set(supported) if supported is not None else None
        self._backend = self._load_backend()

    def _supports(self, code: str) -> bool:
        return self.supported is None or code in self.supported

    def _load_backend(self):
        try:
            import fasttext  # type: ignore

            model_path = os.environ.get("FASTTEXT_LID_MODEL", "lid.176.ftz")
            if not os.path.isabs(model_path) and not os.path.exists(model_path):
                # Resolve relative to the project root, not the CWD.
                candidate = os.path.join(os.path.dirname(os.path.dirname(__file__)), model_path)
                if os.path.exists(candidate):
                    model_path = candidate
            if os.path.exists(model_path):
                model = fasttext.load_model(model_path)
                return ("fasttext", model)
        except ImportError:
            pass

        try:
            import langdetect  # type: ignore
            from langdetect import DetectorFactory

            DetectorFactory.seed = 0  # deterministic results
            return ("langdetect", langdetect)
        except ImportError:
            pass

        return ("none", None)

    def _fallback(self, previous: Optional[str], confidence: float, backend: str,
                  script: str) -> LanguageResult:
        code = previous or self.default_lang
        return LanguageResult(code, confidence, backend, confident=False, script=script)

    def detect(self, text: str, previous: Optional[str] = None) -> LanguageResult:
        """``previous`` is the conversation's last language; it wins over the
        default when this text is too short or ambiguous to classify."""
        text = (text or "").strip()
        if not text:
            return self._fallback(previous, 0.0, "empty", "other")

        script = _script_of(text)

        if script == "devanagari" and self._supports("hi"):
            return LanguageResult("hi", 0.95, "script", script=script)

        if script == "latin" and self._supports("hi"):
            markers, words = _romanized_hindi_score(text)
            if markers >= 2 or (markers == 1 and words <= 3):
                return LanguageResult("hi", 0.8, "romanized", script=script)

        backend_name, backend = self._backend
        # One or two words rarely prove a language switch ("ok" scores 0.63
        # English); mid-conversation, demand stronger evidence to leave it.
        threshold = self.min_confidence
        if previous and len(text.split()) <= 2:
            threshold = max(threshold, _SHORT_TEXT_SWITCH_CONFIDENCE)

        if backend_name == "fasttext":
            text_clean = text.replace("\n", " ")
            labels, probs = backend.predict(text_clean, k=1)
            code = labels[0].replace("__label__", "")
            confidence = float(probs[0])
            if confidence < (self.min_confidence if code == previous else threshold):
                return self._fallback(previous, confidence, "fasttext_low_conf", script)
            return LanguageResult(code, confidence, "fasttext", script=script)

        if backend_name == "langdetect":
            try:
                langs = backend.detect_langs(text)
                top = langs[0]
                if top.prob < (self.min_confidence if top.lang == previous else threshold):
                    return self._fallback(previous, top.prob, "langdetect_low_conf", script)
                return LanguageResult(top.lang, top.prob, "langdetect", script=script)
            except Exception:
                return self._fallback(previous, 0.0, "langdetect_error", script)

        # No backend installed — degrade to previous/default rather than crash.
        return self._fallback(previous, 0.0, "no_backend", script)
