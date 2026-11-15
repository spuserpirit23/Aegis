from typing import Any

from .backend import GenerationBackend, GenerationRequest, GenerationResult
from .scripted import ScriptStore, render_script, script_languages


class OfflineBackend(GenerationBackend):
    """Last link in the chain: always answers, never touches the network.

    Used when no model is configured or the model call failed. It answers,
    in order of preference:

    1. ``context["directive"]`` — a deterministic outcome the planner already
       decided (confirm a name, report a confirmed action, ...).
    2. ``context["intent"]`` — any scripted intent, even ones normally left
       to the model when it is available.
    3. An honest "I'm offline" message (``offline_<reason>``).

    Replies use the request's language when scripts exist for it, otherwise
    the default language."""

    name = "offline"

    def __init__(self, scripts: ScriptStore, default_language: str = "en"):
        self.scripts = scripts
        self.default_language = default_language

    def generate(self, request: GenerationRequest) -> GenerationResult:
        context: dict[str, Any] = request.context or {}
        languages = [lang for lang in script_languages(request) if lang in self.scripts]
        language = languages[0] if languages else self.default_language
        fallback = languages[1] if len(languages) > 1 else None
        variants = context.get("variants", ())
        slots = dict(context.get("slots") or {})

        candidates: list[tuple[str, dict]] = []
        directive = context.get("directive")
        if directive:
            candidates.append((directive["intent"], {**slots, **directive.get("slots", {})}))
        if context.get("intent"):
            candidates.append((context["intent"], slots))
        reason = context.get("offline_reason", "unavailable")
        candidates.append((f"offline_{reason}", slots))
        candidates.append(("offline_unavailable", slots))

        for key, values in candidates:
            for lang in (language, fallback):
                text = render_script(self.scripts, lang, key, variants, values) if lang else ""
                if text:
                    return GenerationResult(text=text, backend=self.name, handled=True,
                                            metadata={"intent": key, "language": lang})
        # Scripts are missing entirely; still never return an empty reply.
        return GenerationResult(text="I'm offline right now.", backend=self.name, handled=True,
                                metadata={"intent": "offline", "language": language})
