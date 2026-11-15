"""Permissions: what each identity tier may do, enforced at the point of use.

Trust (brain/trust.py) shapes *tone*; permission decides *actions*. They are
deliberately separate: high trust never unlocks a skill on its own, and a
skill's minimum tier is checked every time it runs.

Tiers come from brain/identity.py: guest < claimed < verified.
Unknown skills are denied. Unknown statuses are treated as guest.

Some allowed skills also need the speaker's explicit approval before each
run (SKILL_REQUIRES_CONFIRMATION). check_permission() reports that as
``allowed=True, requires_confirmation=True``; the caller must hold the
action as pending (brain/actions.py) and only run it once the speaker says
yes, re-checking with ``confirmed=True`` at that point.
"""
from __future__ import annotations

from dataclasses import dataclass

from brain.identity import AuthStatus


@dataclass(frozen=True)
class Permission:
    allowed: bool
    reason: str
    requires_confirmation: bool = False
    required_status: str | None = None


# Minimum identity tier per skill. remember_fact is open to guests only so a
# guest's introduction can be routed into the name-confirmation flow; the
# skill itself refuses to persist anything for a guest (see GUEST_POLICY).
SKILL_MIN_STATUS: dict[str, AuthStatus] = {
    "get_weather": AuthStatus.GUEST,
    "remember_fact": AuthStatus.GUEST,
    "forget_fact": AuthStatus.CLAIMED,
}

# Skills that never run on the model's say-so alone: destructive or
# outward-facing actions wait for the speaker to approve them.
SKILL_REQUIRES_CONFIRMATION: frozenset[str] = frozenset({"forget_fact"})

# Non-skill capabilities, by minimum tier.
CAPABILITY_MIN_STATUS: dict[str, AuthStatus] = {
    "converse": AuthStatus.GUEST,
    "propose_identity": AuthStatus.GUEST,
    "persist_facts": AuthStatus.CLAIMED,
    "persist_history": AuthStatus.CLAIMED,
    "view_own_facts": AuthStatus.CLAIMED,
    "high_trust": AuthStatus.VERIFIED,
    "enter_protected_profile": AuthStatus.VERIFIED,
}

# Human-readable statement of guest rights, surfaced by the bridge/UI.
GUEST_POLICY = {
    "can": ["converse", "use get_weather", "introduce themselves (name needs confirmation)"],
    "cannot": [
        "save facts or history (guest memory is shared and never written to disk)",
        "rise above LOW trust",
        "enter a profile protected by a credential",
    ],
}


def _status(auth_status) -> AuthStatus:
    if isinstance(auth_status, AuthStatus):
        return auth_status
    try:
        return AuthStatus(str(auth_status).lower())
    except ValueError:
        return AuthStatus.GUEST


def allowed_skills(auth_status=AuthStatus.VERIFIED) -> list[str]:
    """Skills usable at ``auth_status`` (default: everything that is enabled)."""
    status = _status(auth_status)
    return sorted(name for name, need in SKILL_MIN_STATUS.items() if status.rank >= need.rank)


def can(auth_status, capability: str) -> bool:
    need = CAPABILITY_MIN_STATUS.get(capability)
    return need is not None and _status(auth_status).rank >= need.rank


_BUILTIN_SKILLS = frozenset(SKILL_MIN_STATUS)
# Plugin skills (plugins/registry.py) register here while their plugin runs.
_REGISTERED_CONFIRMATION: set[str] = set()


def register_skill(name: str, min_status, requires_confirmation: bool = False) -> None:
    """Add a plugin skill's policy. Built-in skills can't be redefined."""
    if name in _BUILTIN_SKILLS:
        raise ValueError(f"'{name}' is a built-in skill; its policy can't be replaced")
    SKILL_MIN_STATUS[name] = _status(min_status)
    if requires_confirmation:
        _REGISTERED_CONFIRMATION.add(name)
    else:
        _REGISTERED_CONFIRMATION.discard(name)


def unregister_skill(name: str) -> None:
    """Remove a plugin skill's policy (no-op for unknown or built-in names)."""
    if name in _BUILTIN_SKILLS:
        return
    SKILL_MIN_STATUS.pop(name, None)
    _REGISTERED_CONFIRMATION.discard(name)


def requires_confirmation(skill_name: str) -> bool:
    return skill_name in SKILL_REQUIRES_CONFIRMATION or skill_name in _REGISTERED_CONFIRMATION


def check_permission(skill_name: str, auth_status=AuthStatus.GUEST,
                     confirmed: bool = False) -> Permission:
    need = SKILL_MIN_STATUS.get(skill_name)
    if need is None:
        return Permission(False, f"Skill '{skill_name}' is not enabled yet.")
    status = _status(auth_status)
    if status.rank < need.rank:
        return Permission(
            False,
            f"Skill '{skill_name}' requires a {need.value} identity (speaker is {status.value}).",
            required_status=need.value,
        )
    if requires_confirmation(skill_name) and not confirmed:
        return Permission(True, "Skill is allowed once the speaker confirms it.",
                          requires_confirmation=True, required_status=need.value)
    return Permission(True, "Skill is allowed.", required_status=need.value)


def policy_table() -> dict:
    tiers = list(AuthStatus)
    return {
        tier.value: {
            "skills": allowed_skills(tier),
            "capabilities": sorted(c for c in CAPABILITY_MIN_STATUS if can(tier, c)),
        }
        for tier in tiers
    }
