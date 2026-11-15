"""
Language engine: detect the language, recognise scripted intents, attach
the reply-language policy, and hand one GenerationRequest to the generation
chain (scripted → local → cloud → offline). This is the only path from a
user utterance to a reply.

Hindi replies follow the user's writing style ("reply style"): Devanagari
in, Devanagari out; romanized Hindi/Hinglish in, romanized out. When an
utterance is too short to tell ("ok"), the conversation's previous style
is kept.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Optional

import yaml

from generation import (
    CloudLLMBackend,
    GenerationBackend,
    GenerationRequest,
    GenerationRouter,
    OfflineBackend,
    ScriptedBackend,
)

from .detector import LanguageDetector, LanguageResult
from .intents import IntentClassifier
from .policy import language_instruction

_HERE = os.path.dirname(__file__)

# Backend name -> RouteResult.source (kept stable for callers and the UI).
_SOURCES = {"cloud": "llm", "local": "local", "scripted": "scripted", "offline": "offline"}
# Script sets for romanized replies: language/<code>_latn.yaml.
_LATIN_SUFFIX = "_latn"


@dataclass
class RouteResult:
    text: str
    lang: str
    source: str                      # "scripted" | "llm" | "offline" | "fallback"
    intent: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    style: Optional[str] = None      # Hindi reply script: "devanagari" | "latin"


class LanguageEngine:
    def __init__(
        self,
        generation: Optional[GenerationRouter] = None,
        cloud_provider=None,
        local_backend: Optional[GenerationBackend] = None,
        config_path: Optional[str] = None,
        scripts_dir: Optional[str] = None,
    ):
        config_path = config_path or os.path.join(_HERE, "config.yaml")
        scripts_dir = scripts_dir or _HERE

        with open(config_path, "r", encoding="utf-8") as f:
            self.config = yaml.safe_load(f) or {}

        self.default_language = self.config.get("default_language", "en")
        self.scripts: dict[str, dict] = {}
        patterns: dict[str, dict] = {}
        for lang in self.config.get("supported_languages", []):
            path = os.path.join(scripts_dir, f"{lang}.yaml")
            if not os.path.exists(path):
                continue
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            self.scripts[lang] = data.get("responses", {})
            patterns[lang] = data.get("patterns", {})
            latin_path = os.path.join(scripts_dir, f"{lang}{_LATIN_SUFFIX}.yaml")
            if os.path.exists(latin_path):
                with open(latin_path, "r", encoding="utf-8") as f:
                    latin = yaml.safe_load(f) or {}
                self.scripts[f"{lang}{_LATIN_SUFFIX}"] = latin.get("responses", {})

        self.scripted_intents = set(self.config.get("scripted_intents", []))
        self.detector = LanguageDetector(
            default_lang=self.default_language,
            min_confidence=self.config.get("min_detection_confidence", 0.5),
            supported=self.config.get("supported_languages"),
        )
        self.intents = IntentClassifier(patterns)

        if generation is None:
            backends: list[GenerationBackend] = [ScriptedBackend(self.scripts, self.scripted_intents)]
            if local_backend is not None:
                backends.append(local_backend)
            if cloud_provider is not None:
                backends.append(CloudLLMBackend(cloud_provider))
            backends.append(OfflineBackend(self.scripts, self.default_language))
            generation = GenerationRouter(backends)
        self.generation = generation

    def detect(self, text: str, previous: Optional[str] = None) -> LanguageResult:
        return self.detector.detect(text, previous=previous)

    def reply(
        self,
        text: str,
        intent: Optional[str] = None,
        context: Optional[dict] = None,
        language: Optional[str] = None,
        previous_language: Optional[str] = None,
        previous_style: Optional[str] = None,
    ) -> RouteResult:
        """Produce a reply. ``language`` forces the reply language;
        ``previous_language``/``previous_style`` are the conversation's last
        language and Hindi script, used when this utterance is too short to
        classify ("ok", "hello")."""
        detected = self.detect(text, previous=previous_language)
        lang = language or detected.code

        if intent is None:
            match = self.intents.match(text, preferred=lang)
            if match:
                intent = match.intent
                # A recognised phrase is better evidence than a low-confidence guess.
                if language is None and not detected.confident:
                    lang = match.language

        style = self._reply_style(lang, detected, previous_style)
        script_language = (f"{lang}{_LATIN_SUFFIX}"
                           if style == "latin" and f"{lang}{_LATIN_SUFFIX}" in self.scripts else None)
        request = GenerationRequest(
            text=text,
            language=lang,
            context={
                **(context or {}),
                "intent": intent,
                "reply_style": style,
                "script_language": script_language,
                "language_instruction": language_instruction(lang, style),
            },
        )
        result = self.generation.generate(request)
        metadata = {**(result.metadata or {}), "detection": detected.raw_backend}
        if not result.handled:
            return RouteResult(result.text, lang, "fallback", intent, metadata, style)
        return RouteResult(result.text, lang, _SOURCES.get(result.backend, result.backend),
                           intent, metadata, style)

    @staticmethod
    def _reply_style(lang: str, detected: LanguageResult,
                     previous_style: Optional[str]) -> Optional[str]:
        if lang != "hi":
            return None
        if detected.code == "hi" and detected.confident:
            return "latin" if detected.script == "latin" else "devanagari"
        # Too short to tell: keep the conversation's style.
        if previous_style in ("latin", "devanagari"):
            return previous_style
        return "latin" if detected.script == "latin" else "devanagari"
