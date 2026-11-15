from collections.abc import Iterable
from typing import Any

from .backend import GenerationBackend, GenerationRequest, GenerationResult

# {"en": {"greeting": "Hello!" | {"known": "Hi {name}", "default": "Hi"}}}
ScriptStore = dict[str, dict[str, Any]]


class _Slots(dict):
    def __missing__(self, key):
        raise KeyError(key)


def render_script(scripts: ScriptStore, language: str, key: str,
                  variants: Iterable[str] = (), slots: dict | None = None) -> str:
    """Render one scripted response, or "" if there is none.

    An entry is a string or a map of variants. Variants are tried in order,
    then "default"; a variant whose placeholders can't all be filled is
    skipped, so "Hello {name}!" never renders as "Hello !"."""
    entry = (scripts.get(language) or {}).get(key)
    if entry is None:
        return ""
    if isinstance(entry, str):
        candidates = [entry]
    else:
        candidates = [entry.get(v) for v in (*variants, "default")]
    values = _Slots({k: v for k, v in (slots or {}).items() if v not in (None, "")})
    for template in candidates:
        if not template:
            continue
        try:
            return str(template).format_map(values)
        except (KeyError, IndexError, ValueError):
            continue
    return ""


def script_languages(request: GenerationRequest) -> list[str]:
    """Script sets to try, most specific first: ``context["script_language"]``
    (e.g. "hi_latn" for romanized Hindi), then the request language."""
    context = request.context or {}
    order = [context.get("script_language"), request.language or ""]
    return [lang for i, lang in enumerate(order) if lang is not None and lang not in order[:i]]


class ScriptedBackend(GenerationBackend):
    """Deterministic responses for recognized intents — the zero-LLM path.

    Declines when the request has no intent, the intent isn't one this
    backend is allowed to answer, the caller has turned scripted replies off
    for this turn (``context["scripted"] = False``), or there is no script in
    the request's language (a model can still answer that language)."""

    name = "scripted"

    def __init__(self, scripts: ScriptStore | None = None, intents: Iterable[str] | None = None):
        self.scripts = scripts or {}
        self.intents = set(intents) if intents is not None else None

    def generate(self, request: GenerationRequest) -> GenerationResult:
        context: dict[str, Any] = request.context or {}
        intent = context.get("intent")
        if not intent or context.get("scripted") is False:
            return GenerationResult(backend=self.name)
        if self.intents is not None and intent not in self.intents:
            return GenerationResult(backend=self.name)
        text = ""
        for language in script_languages(request):
            text = render_script(self.scripts, language, intent,
                                 context.get("variants", ()), context.get("slots"))
            if text:
                break
        if not text:
            return GenerationResult(backend=self.name)
        return GenerationResult(text=text, backend=self.name, handled=True,
                                metadata={"intent": intent})
