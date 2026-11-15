"""Local small-language-model backend: one link in the existing chain.

    scripted -> local -> cloud -> offline

It never answers turns that carry a planner directive (name confirmation,
confirmed-action outcomes...): those stay deterministic in the scripted
offline text or go to the cloud model. It declines (so the next backend
answers) when no local model is usable, nothing fits in RAM, a request
needs tools while the cloud is available, the model fails or times out, or
the reply fails validation (wrong script, model leaks its stock identity).
"""
import re
from collections.abc import Callable
from typing import Any

from .backend import GenerationBackend, GenerationRequest, GenerationResult
from .models.manager import ModelManager
from .models.provider import Message, ModelError
from .models.selector import TASK_TOOLS, ModelSelector

PromptBuilder = Callable[[GenerationRequest], list[Message]]

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)
_SPEAKER_PREFIX = re.compile(r"^\s*(aegis|assistant)\s*:\s*", re.IGNORECASE)
# The base models' trained-in identity must never replace Aegis's.
_FOREIGN_IDENTITY = re.compile(r"\b(qwen|alibaba|通义)\b", re.IGNORECASE)
_STOP = ("\nUser:", "\nuser:", "\nUSER:")


def clean_reply(text: str) -> str:
    text = (text or "").strip()
    for _ in range(2):  # '"Aegis: hi"' and 'Aegis: "hi"' both reduce to 'hi'
        if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
            text = text[1:-1].strip()
        text = _SPEAKER_PREFIX.sub("", text)
    return text


def language_matches(text: str, language: str | None, style: str | None) -> bool:
    letters = _LETTER.findall(text)
    if not letters:
        return False
    deva = len(_DEVANAGARI.findall(text)) / len(letters)
    if language == "hi" and style != "latin":
        return deva >= 0.5
    return deva < 0.2  # romanized Hindi/Hinglish and English: Latin script


def default_messages(request: GenerationRequest) -> list[Message]:
    context = request.context or {}
    system = "You are Aegis, a helpful assistant. Keep replies short."
    if context.get("language_instruction"):
        system += "\n\n" + context["language_instruction"]
    return [{"role": "system", "content": system}, {"role": "user", "content": request.text}]


class LocalModelBackend(GenerationBackend):
    name = "local"

    def __init__(self, manager: ModelManager, selector: ModelSelector,
                 prompt_builder: PromptBuilder | None = None,
                 cloud_available: Callable[[], bool] = lambda: False):
        self.manager = manager
        self.selector = selector
        self.prompt_builder = prompt_builder or default_messages
        self.cloud_available = cloud_available

    def _decline(self, **metadata: Any) -> GenerationResult:
        return GenerationResult(backend=self.name, metadata=metadata)

    def available(self) -> bool:
        return bool(self.manager.usable())

    def generate(self, request: GenerationRequest) -> GenerationResult:
        context = request.context or {}
        if context.get("directive"):
            return self._decline(reason="directive is answered deterministically")
        usable = self.manager.usable()
        if not usable:
            reasons = {n: self.manager.unavailable_reason(n) for n in self.manager.specs}
            return self._decline(reason="no local model usable", models=reasons)

        selection = self.selector.select(request.text, request.language,
                                         loaded=self.manager.loaded_name, usable=usable,
                                         fits=self.manager.fits)
        if selection.task == TASK_TOOLS and self.cloud_available():
            return self._decline(reason="needs tools; deferring to cloud", task=selection.task)
        if not selection.candidates:
            return self._decline(reason="no suitable local model", task=selection.task,
                                 detail=selection.reason)

        messages = self.prompt_builder(request)
        style = context.get("reply_style")
        attempts: list[str] = []
        for name in selection.candidates:
            try:
                output, info = self.manager.generate(name, messages, stop=_STOP)
            except ModelError as exc:
                attempts.append(f"{name}: {type(exc).__name__}: {exc}")
                continue
            text = clean_reply(output.text)
            if not text:
                attempts.append(f"{name}: empty reply")
            elif _FOREIGN_IDENTITY.search(text):
                attempts.append(f"{name}: reply broke Aegis identity")
            elif not language_matches(text, request.language, style):
                attempts.append(f"{name}: reply not in {request.language}/{style or 'default'}")
            else:
                return GenerationResult(text=text, backend=self.name, handled=True, metadata={
                    "model": name, "task": selection.task, "route": selection.reason,
                    "load_s": info.load_s, "generation_s": round(info.generation_s, 3),
                    "truncated": info.truncated, "tokens": info.completion_tokens,
                    **({"attempts": attempts} if attempts else {}),
                })
        # Report as an error so the planner surfaces it (last_generation_error).
        return self._decline(error="; ".join(attempts), task=selection.task, route=selection.reason)
