"""Deterministic task-based model routing.

Same request + same resident model + same availability = same choice.
No model is consulted to pick a model.

Task classes:
  needs_tools  weather, remembering/forgetting facts: local models have no
               tools, so these defer to the cloud when it is available.
  hindi        any Hindi (Devanagari or romanized/Hinglish) -> large model.
  complex      long input or reasoning words ("why", "explain", "kyun") -> large.
  simple       everything else -> small.

Swap avoidance: if the resident model's tier already meets the task's
tier, it is used instead of loading another model (a swap costs seconds
on a Raspberry Pi). If the preferred model is unusable or doesn't fit in
RAM, a smaller one is tried only when that task allows downgrading.
"""
import re
from dataclasses import dataclass, field

from .provider import ModelSpec

TASK_SIMPLE, TASK_COMPLEX, TASK_HINDI, TASK_TOOLS = "simple", "complex", "hindi", "needs_tools"

# Devanagari vowel signs and viramas aren't \w, so a plain \w+ splits
# "मौसम" into "म", "सम" and Devanagari markers would never match. Include the
# whole Devanagari block except the danda punctuation (U+0964, U+0965).
_WORD = re.compile(r"[\wऀ-ॣ०-ॿ]+", re.UNICODE)


@dataclass(frozen=True)
class RoutingPolicy:
    small: str
    large: str
    long_input_words: int = 14
    complex_markers: tuple[str, ...] = ()
    tool_markers: tuple[str, ...] = ()
    downgrade: dict[str, bool] = field(default_factory=lambda: {TASK_COMPLEX: True, TASK_HINDI: False})


@dataclass(frozen=True)
class Selection:
    task: str
    candidates: tuple[str, ...]     # in order of preference; empty = decline
    reason: str


def _has_marker(text: str, words: set[str], markers: tuple[str, ...]) -> bool:
    for marker in markers:
        marker = marker.lower()
        if (" " in marker and marker in text) or marker in words:
            return True
    return False


class ModelSelector:
    def __init__(self, policy: RoutingPolicy, specs: dict[str, ModelSpec]):
        self.policy = policy
        self.specs = specs

    def classify(self, text: str, language: str | None) -> str:
        lowered = (text or "").lower()
        words = set(_WORD.findall(lowered))
        if _has_marker(lowered, words, self.policy.tool_markers):
            return TASK_TOOLS
        if language == "hi":
            return TASK_HINDI
        if len(_WORD.findall(lowered)) > self.policy.long_input_words or \
                _has_marker(lowered, words, self.policy.complex_markers):
            return TASK_COMPLEX
        return TASK_SIMPLE

    def select(self, text: str, language: str | None, *, loaded: str | None,
               usable: list[str], fits=lambda name: True) -> Selection:
        task = self.classify(text, language)
        base = TASK_COMPLEX if task == TASK_TOOLS else task  # tool asks are long-form when local
        preferred = self.policy.small if base == TASK_SIMPLE else self.policy.large
        want_tier = self.specs[preferred].tier

        order: list[str] = []
        if loaded in usable and self.specs[loaded].tier >= want_tier:
            order.append(loaded)                      # already good enough: no swap
        order.append(preferred)
        if base == TASK_SIMPLE:
            order.append(self.policy.large)           # small missing -> large still works
        elif self.policy.downgrade.get(base, False):
            order.append(self.policy.small)

        seen, candidates, skipped = set(), [], []
        for name in order:
            if name in seen or name not in self.specs:
                continue
            seen.add(name)
            if name not in usable:
                skipped.append(f"{name}: unavailable")
            elif not fits(name):
                skipped.append(f"{name}: not enough RAM")
            else:
                candidates.append(name)
        reason = f"task={task}" + (f"; skipped {', '.join(skipped)}" if skipped else "")
        return Selection(task, tuple(candidates), reason)
