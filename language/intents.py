"""
Deterministic intent recognition for scripted (zero-LLM) replies.

Matching is whole-utterance against phrase lists kept in each language's
script file (``patterns:`` in en.yaml / hi.yaml). "hello" is a greeting;
"hello, what's the weather in Delhi?" is not, and goes to the model. That
keeps scripted replies from swallowing real requests.
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

# Ways of addressing the assistant that shouldn't block a match ("hi aegis").
_ADDRESS_WORDS = {"aegis", "एजिस", "ईजिस"}
_PUNCT = re.compile(r"[\s\.,!?;:'\"()\[\]\-–—…।॥~*]+")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").lower()
    # Drop emoji and other symbols; keep letters, combining marks and digits.
    text = "".join(ch for ch in text if not unicodedata.category(ch).startswith(("S", "C")))
    words = [w for w in _PUNCT.split(text) if w and w not in _ADDRESS_WORDS]
    return " ".join(words)


@dataclass(frozen=True)
class IntentMatch:
    intent: str
    language: str


class IntentClassifier:
    def __init__(self, patterns: dict[str, dict[str, Iterable[str]]]):
        """patterns: {"en": {"greeting": ["hi", "hello"]}, "hi": {...}}"""
        self._index: dict[str, dict[str, str]] = {}
        for lang, by_intent in (patterns or {}).items():
            table = self._index.setdefault(lang, {})
            for intent, phrases in (by_intent or {}).items():
                for phrase in phrases or []:
                    key = normalize(str(phrase))
                    if key:
                        table.setdefault(key, intent)

    def match(self, text: str, preferred: Optional[str] = None) -> Optional[IntentMatch]:
        """Return the intent of a whole-utterance phrase match, or None.

        The preferred language's phrases are checked first, so a phrase that
        exists in two languages resolves to the conversation's language."""
        key = normalize(text)
        if not key:
            return None
        order = ([preferred] if preferred in self._index else []) + \
                [lang for lang in self._index if lang != preferred]
        for lang in order:
            intent = self._index[lang].get(key)
            if intent:
                return IntentMatch(intent, lang)
        return None
