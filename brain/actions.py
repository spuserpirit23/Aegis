"""Pending actions: the confirmation workflow for skills that need approval.

When the model asks to run a skill listed in
permission.SKILL_REQUIRES_CONFIRMATION, nothing runs. The planner records a
PendingAction and tells the model to ask the speaker. The speaker's *next*
message decides it:

- yes  -> permission is re-checked (with confirmed=True) and the skill runs
- no   -> cancelled
- anything else -> cancelled as superseded; a later stray "yes" can't
  approve an action the conversation has moved past
- too late (ttl) -> expired, not run

A pending action is bound to the user who was speaking when it was
requested and is dropped whenever the speaker changes or the conversation
is reset. At most one action is pending at a time.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field

DEFAULT_TTL_S = 120.0


@dataclass
class PendingAction:
    skill: str
    arguments: dict
    user_id: str
    description: str               # short verb phrase: 'forget your "project"'
    created_at: float = field(default_factory=time.time)
    ttl_s: float = DEFAULT_TTL_S
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def expired(self, now: float | None = None) -> bool:
        return (now if now is not None else time.time()) - self.created_at > self.ttl_s

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "skill": self.skill,
            "arguments": dict(self.arguments),
            "description": self.description,
            "expires_in_s": max(0, round(self.created_at + self.ttl_s - time.time(), 1)),
        }


def describe_action(skill: str, arguments: dict) -> str:
    """Human-readable phrase for a confirmation question."""
    if skill == "forget_fact":
        return f'forget your "{arguments.get("key", "")}"'
    args = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
    return f"run {skill}({args})"
