import os
import json
import re
import threading
import time
from dataclasses import replace
from pathlib import Path
from google import genai

from skills.weather import get_weather, TOOL_SCHEMA as WEATHER_SCHEMA
from brain.mind import Mind
from brain.trust import trust_level
from brain.emotion import compute_emotion
from brain.emotion_engine import legacy_label
from brain.emotion_context import ResponseEmotionContext
from brain.emotion_providers import build_emotion_engine
from brain.event_bus import EventBus
from brain.memory import GUEST_KEY, extract_name, parse_confirmation
from brain.permission import can, check_permission
from brain.audit import actor_of, audit
from brain.actions import PendingAction, describe_action
from brain.identity import (AuthStatus, IdentityVerificationRequired, VerificationResult,
                            VerifierRegistry, default_registry)
from generation import GenerationRequest, GenerationResult, LocalModelBackend
from generation.models import build_manager, load_config, local_models_enabled
from language.engine import LanguageEngine, RouteResult
from language.policy import example_exchange
from plugins import build_registry

MODEL = "gemini-3.6-flash"          # default cloud model
MODEL_ENV = "AEGIS_MODEL"           # overrides MODEL (set in the environment or .env)
API_KEY_ENV = "GEMINI_API_KEY"
PROVIDER = "gemini"

_TOOL_USE_INSTRUCTION = (
    "Use the weather tool when asked about weather. When the user "
    "shares something worth remembering long-term — their name or "
    "nickname, a stated preference, an ongoing project — call "
    "remember_fact to save it. Don't call it for one-off "
    "conversational details that don't need to persist. When the user "
    "asks you to forget something you know about them, call forget_fact; "
    "it will not run until they confirm, so if the result says it is "
    "awaiting confirmation, ask them a short yes/no question and don't "
    "claim it is done."
)

_LOCAL_LIMITS_INSTRUCTION = (
    "In this mode you have no tools: you cannot check the weather, look "
    "anything up, or save or delete memories. If asked, say so briefly. "
    "Never claim to have done something you did not do. Reply in one to "
    "three short spoken sentences."
)

_ASK_NAME_INSTRUCTION = (
    "You don't know who you're talking to yet. Naturally ask their "
    "name early in this reply — don't make it the whole reply, just "
    "work it in. Once they answer, you'll recognize them in future "
    "conversations."
)

mind = Mind()
mind.load()

REMEMBER_SCHEMA = {
    "type": "function",
    "name": "remember_fact",
    "description": (
        "Save a durable fact about the user for future conversations "
        "— their name/nickname, preferences, ongoing projects, etc. "
        "Not for one-off details that don't need to persist."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "Short label, e.g. 'nickname', 'name', 'project'"},
            "value": {"type": "string", "description": "The fact to remember"},
        },
        "required": ["key", "value"],
    },
}

FORGET_SCHEMA = {
    "type": "function",
    "name": "forget_fact",
    "description": (
        "Delete a saved fact about the user (by its key) when they ask you "
        "to forget it. Requires the user's explicit confirmation: the first "
        "call only requests it."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "key": {"type": "string", "description": "Key of the fact to delete, e.g. 'project'"},
        },
        "required": ["key"],
    },
}

TOOLS = [WEATHER_SCHEMA, REMEMBER_SCHEMA, FORGET_SCHEMA]

# Stored in the user bucket's runtime ``state`` (never in ``facts``).
_INTERACTION_KEY = "_last_interaction_id"

# Facts that define who someone is go through the confirmation flow, never
# through free-text "my X is Y" capture or an unconfirmed tool call.
_IDENTITY_FACT_KEYS = ("name", "nickname")

_EXPLICIT_FACT_PATTERNS = (
    re.compile(r"\bmy\s+([a-z][a-z0-9 _-]{1,30})\s+is\s+(.+)$", re.IGNORECASE),
    re.compile(r"\bremember\s+(?:that\s+)?my\s+([a-z][a-z0-9 _-]{1,30})\s+is\s+(.+)$", re.IGNORECASE),
)


def load_env_file(path: str | None = None) -> dict[str, str]:
    env_path = Path(path or os.path.join(os.path.dirname(__file__), "..", ".env"))
    if not env_path.exists():
        return {}
    values: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"\'')
        if key and value:
            os.environ.setdefault(key, value)
            values[key] = value
    return values


class PlannerFallbackError(RuntimeError):
    pass


class Planner:
    """
    NOTE on identity: self.memory is the multi-user Memory store
    (memory.py). self.current_user is a UserMemory view for whoever we
    currently believe we're talking to. A name is only adopted after an
    explicit self-introduction ("my name is X", "call me X", or an
    utterance that is nothing but "I'm X") AND a "yes" when Aegis asks
    to confirm it. Until then the speaker is the shared, non-persistent
    guest. This is still NOT verified identity — no voice or face
    recognition; anyone can claim to be anyone. A confirmed claim gives
    auth_status "claimed", which trust caps at MEDIUM. A profile with an
    enrolled credential (brain/identity.py) cannot be entered by claiming
    its name at all: verify_identity() is the only way in, and it yields
    "verified", the only status that can reach HIGH trust.

    Concurrency: one turn at a time. respond(), reset_conversation() and
    set_user() hold self._lock, so overlapping bridge requests are
    serialized instead of interleaving user/emotion state.

    Replies: every turn goes through self.language_engine (language/engine.py),
    which detects the language and tries scripted → local → cloud → offline.
    The local backend runs small GGUF models (generation/models.yaml) with a
    compact prompt from build_local_messages(); the planner is the cloud
    provider (generate()). When neither model can answer, the offline
    backend still answers deterministically in the user's language. Skills that need approval (forget_fact) are held as
    self.pending_action until the speaker's next message — see brain/actions.py.
    """

    def __init__(self, memory, verifiers: VerifierRegistry | None = None, embodiment=None):
        # The body Aegis runs in (hal.Embodiment). The planner never drives
        # devices: it uses the body's self-description for honest self-talk
        # and hands the embodiment to the plugin registry.
        self.embodiment = embodiment
        load_env_file()
        api_key = os.environ.get(API_KEY_ENV)
        self.memory = memory  # multi-user Memory
        self._lock = threading.RLock()
        configured_model = os.environ.get(MODEL_ENV, "").strip()
        self.model = configured_model or MODEL
        self.model_source = f"env:{MODEL_ENV}" if configured_model else "default"
        self.verifiers = verifiers or default_registry()
        # Always a valid view; starts as the shared, non-persistent guest.
        self.current_user = memory.get_user(GUEST_KEY)
        self._asked_name_this_session = False
        self.pending_name: str | None= None   # awaiting the speaker's "yes"
        self._identity_note: str | None = None  # per-turn [IDENTITY] guidance
        # Same decision as _identity_note, as a scripted intent for offline replies.
        self._identity_directive: dict | None = None
        self.pending_action: PendingAction | None = None  # awaiting the speaker's "yes"
        self._action_note: str | None = None        # per-turn [ACTION] guidance
        self._action_directive: dict | None = None
        self.last_language: str | None = None       # language of the last reply
        self.last_style: str | None = None          # Hindi reply script of the last reply
        self.last_route: dict = {}                  # how the last reply was produced
        self.model_replies = 0                      # replies the cloud model actually produced
        self.local_replies = 0                      # replies a local model produced
        self.last_local: dict | None = None         # model/timing of the last local reply
        self.last_backend_errors: dict[str, str] = {}  # backend -> error, last turn
        self.client = None
        self.last_trust = trust_level(self.current_user)
        self.last_emotion = "neutral"
        # Structured, entity-aware emotion state. Perception of the user stays
        # separate from AEGIS's own regulated state; the engine never replies.
        self.event_bus = EventBus()
        if api_key:
            self.client = genai.Client(api_key=api_key)
        # Provider comes from AEGIS_EMOTION_PROVIDER (default: rule-based).
        self.emotion_engine = build_emotion_engine(event_bus=self.event_bus, cloud_client=self.client)
        self.last_observation = None
        self.last_emotion_state = None
        # Typed per-turn context for prompts and the UI (see brain/emotion_context.py).
        self.emotion_context = ResponseEmotionContext.baseline()

        # Plugins (plugins/plugins.yaml, all off by default) add skills next
        # to the built-in ones; AEGIS_PLUGINS=0 turns the system off.
        self.plugins = build_registry(event_bus=self.event_bus,
                                      reserved_skills=[t["name"] for t in TOOLS],
                                      embodiment=embodiment)
        self.tools = [*TOOLS, *self.plugins.tool_schemas()]

        # Local models are optional (AEGIS_LOCAL_MODELS=0 disables them);
        # without usable weights the local backend declines every turn.
        self.local_backend = self._build_local_backend()
        # Built with or without a key: without one, generate() declines and
        # the next backend answers.
        self.language_engine = LanguageEngine(cloud_provider=self,
                                              local_backend=self.local_backend)
        self.skills = {
            "get_weather": get_weather,
            "remember_fact": self._remember_fact,
            "forget_fact": self._forget_fact,
            # Plugin skills run through the registry: timeouts, error capture, benching.
            **self.plugins.handlers(),
        }

    def close(self) -> None:
        """Stop plugins and unload local models. Safe to call more than once."""
        with self._lock:
            self.plugins.stop_all()
            if self.local_backend is not None:
                self.local_backend.manager.close()

    def _build_local_backend(self) -> LocalModelBackend | None:
        self.local_config = None
        if not local_models_enabled():
            return None
        try:
            config = load_config()
            extra = tuple(m for m in self.plugins.markers() if m not in config.policy.tool_markers)
            if extra:
                # Plugin skills are tools too: route those requests like weather.
                config.policy = replace(config.policy,
                                        tool_markers=config.policy.tool_markers + extra)
            manager, selector = build_manager(config)   # resolves models.yaml `runtime:`
        except (OSError, ValueError, KeyError, TypeError, ImportError, AttributeError) as exc:
            print(f"[models] local models disabled: bad config ({type(exc).__name__}: {exc})")
            return None
        self.local_config = config
        backend = LocalModelBackend(manager, selector, prompt_builder=self.build_local_messages,
                                    cloud_available=lambda: self.client is not None)
        if manager.usable():
            manager.start_reaper()
            if config.preload:
                manager.preload(config.preload)
        else:
            reasons = {n: manager.unavailable_reason(n) for n in manager.specs}
            print(f"[models] no local model usable: {reasons}")
        return backend

    @property
    def _body_description(self) -> str | None:
        return self.embodiment.self_description if self.embodiment is not None else None

    @property
    def local_available(self) -> bool:
        return self.local_backend is not None and self.local_backend.available()

    @property
    def uses_fallback(self) -> bool:
        """True when no cloud model is configured (cloud replies are unavailable)."""
        return self.client is None

    @property
    def last_generation_error(self) -> str | None:
        return self.last_route.get("error")

    def provider_info(self) -> dict:
        """What actually produces replies, read from live configuration.

        ``backends`` is the language engine's real fallback chain; the model
        only answers when an API key configured a client."""
        generation = getattr(self.language_engine, "generation", None)
        backends = [getattr(b, "name", type(b).__name__) for b in getattr(generation, "backends", [])]
        return {
            "provider": PROVIDER,
            "model": self.model,
            "model_source": self.model_source,
            "configured": self.client is not None,
            "api_key_env": API_KEY_ENV,
            "backends": backends,
            "active_backend": ("local" if self.local_available
                               else "cloud" if self.client is not None else "offline"),
            "last_reply_source": self.last_route.get("source"),
            "last_error": self.last_generation_error,
            "model_replies": self.model_replies,
            "emotion_provider": getattr(self.emotion_engine, "provider_name", None),
            "local_replies": self.local_replies,
            "last_local": self.last_local,
            "local": (self.local_backend.manager.status()
                      if self.local_backend is not None else None),
            "aegis_version": __import__("aegis").__version__,
            "plugins": self.plugins.status(),
            "embodiment": self.embodiment.status() if self.embodiment is not None else None,
        }

    def _forget_fact(self, key: str) -> dict:
        key = str(key).strip()
        if not can(self.current_user.auth_status, "persist_facts"):
            return {"ok": False, "error": "guest speakers have no saved facts"}
        if key.startswith("_") or key.lower() == "name":
            return {"ok": False, "error": "that key can't be deleted"}
        if not self.current_user.forget_fact(key):
            return {"ok": False, "error": f"no saved fact called '{key}'"}
        return {"ok": True, "forgotten": key}

    def _remember_fact(self, key: str, value: str) -> dict:
        key = str(key).strip()
        value = str(value).strip()
        if key.lower() in _IDENTITY_FACT_KEYS and self.current_user.is_guest:
            # A model-inferred name is only a candidate, same as a typed one.
            self._propose_name(value)
            return {"ok": False, "pending_confirmation": True,
                    "message": f"Ask the user to confirm their name is {value} before it is saved."}
        if not can(self.current_user.auth_status, "persist_facts"):
            audit("permission.denied", outcome="denied", actor=actor_of(self.current_user),
                  action="persist_fact", key=key)
            return {"ok": False, "error": "guest speakers cannot save persistent facts; "
                                          "confirm the user's name first"}
        if key.startswith("_"):
            return {"ok": False, "error": "reserved key"}
        if key.lower() == "name":
            # The profile's name mirrors its identity record; renaming who someone
            # *is* goes through the identity flow, not a model tool call.
            return {"ok": False, "error": "the profile name can't be changed by the model"}
        self.current_user.remember_fact(key, value)
        return {"ok": True, "saved": {key: value}}

    def _propose_name(self, name: str) -> None:
        audit("identity.proposed", actor=actor_of(self.current_user), claimed_name=name)
        self.pending_name = name
        self._cancel_pending_action("superseded_by_identity")  # one yes/no at a time
        self._identity_note = (
            f"The speaker may have introduced themselves as \"{name}\". Before "
            f"treating them as {name}, ask them to confirm in a short, natural way "
            f"(e.g. \"Just to check, should I remember you as {name}?\"). Do not "
            f"assume it's true yet."
        )
        self._identity_directive = {"intent": "confirm_name", "slots": {"name": name}}

    def _set_user(self, display_name: str, auth_status=AuthStatus.CLAIMED,
                  verified_by: str | None = None, via: str = "conversation"):
        previous = actor_of(self.current_user)
        self.current_user = self.memory.get_user(display_name, auth_status, verified_by)
        audit("identity.switched", actor=actor_of(self.current_user), previous=previous, via=via)
        self.pending_name = None
        # An approval belongs to whoever was asked; never carry it across speakers.
        self._cancel_pending_action("speaker_changed")
        self.last_language = None
        self.last_style = None
        self._asked_name_this_session = False
        self.last_emotion_state = None
        self.emotion_context = ResponseEmotionContext.baseline()
        self.last_trust = trust_level(self.current_user)

    def protected_methods(self, display_name: str) -> list[str]:
        """Verification methods enrolled on an existing profile ([] = unprotected)."""
        return self.verifiers.enrolled_methods(self.memory.identity_record(display_name))

    def set_user(self, display_name: str, via: str = "settings") -> None:
        """Explicit identity selection (e.g. from the settings panel).

        Yields a *claimed* identity. Raises IdentityVerificationRequired for a
        profile with an enrolled credential; use verify_identity() instead."""
        with self._lock:
            methods = self.protected_methods(display_name)
            if methods and not self._is_verified_as(display_name):
                audit("identity.switch_blocked", outcome="denied",
                      actor=actor_of(self.current_user), target=display_name,
                      via=via, required=methods)
                raise IdentityVerificationRequired(display_name, methods)
            if self._is_verified_as(display_name):
                return  # already verified as this profile; don't downgrade
            self._set_user(display_name, via=via)

    def _is_verified_as(self, display_name: str) -> bool:
        user = self.current_user
        return (user.auth_status is AuthStatus.VERIFIED
                and user.key == display_name.strip().lower())

    def verify_identity(self, display_name: str, method: str, secret: str) -> VerificationResult:
        """Prove control of a profile's credential; on success the session
        becomes that user with auth_status "verified"."""
        with self._lock:
            record = self.memory.identity_record(display_name)
            if record is None:
                result = VerificationResult(False, method, "unknown profile")
            else:
                result = self.verifiers.verify(record["user_id"], record, method, str(secret))
            audit("identity.verify", outcome="ok" if result.ok else "denied",
                  actor=actor_of(self.current_user), target=display_name,
                  target_user_id=(record or {}).get("user_id"), method=method,
                  reason=result.reason or None, retry_after_s=result.retry_after_s)
            if result.ok:
                self._set_user(display_name, AuthStatus.VERIFIED, verified_by=method,
                               via=f"verify:{method}")
            return result

    def sign_out(self) -> None:
        """Drop back to the shared guest identity (conversation state is kept
        with the profile it belongs to)."""
        with self._lock:
            if not self.current_user.is_guest:
                self._set_user(GUEST_KEY, via="sign_out")

    def _resolve_speaker(self, user_text: str):
        """Self-declared, *confirmed* identity only — see class docstring."""
        self._identity_note = None
        self._identity_directive = None
        candidate = extract_name(user_text)

        if self.pending_name is not None:
            pending = self.pending_name
            answer = parse_confirmation(user_text)
            same = candidate is None or candidate.strip().lower() == pending.strip().lower()
            if answer is True and same:
                methods = self.protected_methods(pending)
                if methods and not self._is_verified_as(pending):
                    # A protected profile can't be entered by saying its name.
                    self.pending_name = None
                    audit("identity.claim_blocked", outcome="denied",
                          actor=actor_of(self.current_user), claimed_name=pending,
                          required=methods)
                    self._identity_note = (
                        f"The profile \"{pending}\" is protected. Do not treat the speaker "
                        f"as {pending} or reveal anything you know about {pending}. Tell "
                        f"them briefly that they need to verify in the Aegis app to use "
                        f"that profile."
                    )
                    self._identity_directive = {"intent": "name_protected",
                                                "slots": {"name": pending}}
                    return
                self._set_user(pending)
                self._identity_note = (
                    f"The speaker just confirmed they are {self.current_user.display_name}."
                )
                self._identity_directive = {"intent": "name_confirmed",
                                            "slots": {"name": self.current_user.display_name}}
                return
            if candidate and not same:
                self._propose_name(candidate)
                return
            self.pending_name = None
            if answer is False:
                audit("identity.rejected", actor=actor_of(self.current_user),
                      claimed_name=pending)
                self._identity_note = (
                    "The speaker said that name was wrong. Don't use it; you may "
                    "ask what you should call them."
                )
                self._identity_directive = {"intent": "name_rejected", "slots": {}}
            return

        if candidate and candidate.strip().lower() != self.current_user.key:
            self._propose_name(candidate)

    def _save_explicit_facts(self, user_text: str) -> None:
        if not can(self.current_user.auth_status, "persist_facts"):
            return
        for pattern in _EXPLICIT_FACT_PATTERNS:
            match = pattern.search(user_text.strip().rstrip(".!?"))
            if not match:
                continue
            key = re.sub(r"\s+", "_", match.group(1).strip().lower())
            value = match.group(2).strip()
            if key and value and key not in _IDENTITY_FACT_KEYS:
                self.current_user.remember_fact(key, value)
            return

    def reset_conversation(self) -> None:
        """Clear everything that belongs to the current conversation: turns,
        the model's interaction chain, pending identity, and emotional state.
        Durable facts and the current (confirmed) identity are kept."""
        with self._lock:
            user = self.current_user
            audit("conversation.reset", actor=actor_of(user))
            user.clear_conversation()
            self.pending_name = None
            self._identity_note = None
            self._identity_directive = None
            self._cancel_pending_action("conversation_reset")
            self._action_note = None
            self._action_directive = None
            self.last_language = None
            self.last_style = None
            self.last_route = {}
            self._asked_name_this_session = False
            self.emotion_engine.reset([f"user:{user.key}", "aegis"])
            self.event_bus.events(clear=True)
            self.last_observation = None
            self.last_emotion_state = None
            self.last_emotion = "neutral"
            self.emotion_context = ResponseEmotionContext.baseline()
            self.last_trust = trust_level(user)

    def _observe_emotion(self, user_text: str) -> None:
        """Update user perception and AEGIS's regulated state for this turn."""
        trust = trust_level(self.current_user)
        entity = f"user:{self.current_user.key}"
        context = {
            "trust": trust,
            "recent_turns": self.current_user.recent()[-4:],
            "user_key": self.current_user.key,
        }
        observation = self.emotion_engine.process(user_text, entity=entity, context=context)
        state = self.emotion_engine.regulate(observation)
        label = legacy_label(state)
        # Preserve the existing trust rule: don't perform warmth toward
        # someone who hasn't earned it yet.
        if trust == "low" and label == "happy":
            label = "neutral"
        self.last_observation = observation
        self.last_emotion_state = state
        self.last_emotion = label
        self.emotion_context = ResponseEmotionContext.from_turn(
            observation=observation,
            user_state=self.emotion_engine.state(entity),
            aegis_state=state,
            label=label,
            trust=trust,
        )

    def _build_system_instruction(self) -> str:
        trust = trust_level(self.current_user)
        if self.last_emotion_state is None:
            self.last_emotion = compute_emotion(self.current_user, trust)
        self.last_trust = trust
        emotion = self.last_emotion

        system = mind.as_prompt(trust=trust, emotion=emotion, embodiment=self._body_description)
        system += "\n\n[TOOL USE]\n" + _TOOL_USE_INSTRUCTION

        if self._identity_note:
            system += "\n\n[IDENTITY]\n" + self._identity_note
        elif self.current_user.is_guest and not self._asked_name_this_session:
            system += "\n\n[IDENTITY]\n" + _ASK_NAME_INSTRUCTION
            self._asked_name_this_session = True

        if self._action_note:
            system += "\n\n[ACTION]\n" + self._action_note

        if self.current_user.facts_as_text():
            system += "\n\n" + self.current_user.facts_as_text()
        # Give the response model calibrated state, not a bare sentiment
        # label. This preserves uncertainty and the distinction between the
        # user's evidence and AEGIS's regulated response tendency.
        affective = self.emotion_context.to_prompt()
        if affective:
            system += "\n\n" + affective
        return system

    # -- turn flow ---------------------------------------------------

    def respond(self, user_text: str) -> str:
        with self._lock:
            self._begin_turn(user_text)
            result = self.language_engine.reply(
                text=user_text,
                context=self._turn_context(),
                previous_language=self.last_language,
                previous_style=self.last_style,
            )
            self._record_route(result)
            if (self.current_user.is_guest and result.intent == "greeting"
                    and result.source not in ("llm", "local")):
                self._asked_name_this_session = True  # the scripted guest greeting asks
            self.current_user.add_turn("assistant", result.text)
            return result.text

    def generate(self, request: GenerationRequest):
        """CloudLLMProvider entry point, called by the language engine when
        no scripted reply applies. Declines when no model is configured so
        the offline backend answers instead."""
        if self.client is None:
            return GenerationResult(backend="cloud", metadata={"reason": "not configured"})
        system = self._build_system_instruction()
        instruction = (request.context or {}).get("language_instruction")
        if instruction:
            system += "\n\n" + instruction
        return self._call_model(request.text, system)

    def build_local_messages(self, request: GenerationRequest) -> list[dict]:
        """Chat messages for a local model: a compact system prompt built from
        the same mind, trust, emotion, identity and memory state as the cloud
        prompt, plus recent turns (local models have no server-side history)."""
        trust = trust_level(self.current_user)
        if self.last_emotion_state is None:
            self.last_emotion = compute_emotion(self.current_user, trust)
        self.last_trust = trust
        parts = [mind.as_compact_prompt(trust=trust, emotion=self.last_emotion,
                                        embodiment=self._body_description)]

        if self._identity_note:
            parts.append(self._identity_note)
        elif self.current_user.is_guest and not self._asked_name_this_session:
            parts.append("You don't know who you're talking to yet; ask their name naturally.")
            self._asked_name_this_session = True
        if self._action_note:
            parts.append(self._action_note)
        facts = self.current_user.facts_as_text()
        if facts:
            parts.append(facts)
        user_state = self.emotion_context.user
        if user_state is not None and user_state.confidence >= 0.5:
            parts.append(f"The user seems {user_state.emotion}; let that shape your tone "
                         f"without saying so.")
        parts.append(_LOCAL_LIMITS_INSTRUCTION)
        instruction = (request.context or {}).get("language_instruction")
        if instruction:
            parts.append(instruction.replace("[LANGUAGE]\n", ""))

        keep = (self.local_config.history_turns if self.local_config else 6) + 1
        history = [t for t in self.current_user.recent() if t["role"] in ("user", "assistant")][-keep:]
        if not history or history[-1] != {"role": "user", "content": request.text}:
            history.append({"role": "user", "content": request.text})
        example = example_exchange(request.language, (request.context or {}).get("reply_style"))
        return [{"role": "system", "content": "\n\n".join(parts)}, *example, *history]

    def _begin_turn(self, user_text: str) -> None:
        self._resolve_pending_action(user_text)
        self._resolve_speaker(user_text)
        self.current_user.add_turn("user", user_text)
        self._save_explicit_facts(user_text)
        self._observe_emotion(user_text)

    def _turn_context(self) -> dict:
        guest = self.current_user.is_guest
        return {
            # Identity and action outcomes need the model (or the offline
            # directive below), not a canned greeting.
            "scripted": not (self._identity_note or self._action_note),
            "directive": self._action_directive or self._identity_directive,
            "variants": ("guest",) if guest else ("known",),
            "slots": {} if guest else {"name": self.current_user.display_name},
            "offline_reason": ("unconfigured" if self.client is None and not self.local_available
                               else "unavailable"),
        }

    def _record_route(self, result: RouteResult) -> None:
        declined = result.metadata.get("declined", [])
        error = next((d["error"] for d in declined if d.get("error")), None)
        self.last_backend_errors = {d["backend"]: d["error"] for d in declined if d.get("error")}
        self.last_language = result.lang
        self.last_style = result.style
        if result.source == "llm":
            self.model_replies += 1
        elif result.source == "local":
            self.local_replies += 1
        self.last_local = ({k: result.metadata.get(k) for k in
                            ("model", "task", "load_s", "generation_s", "truncated", "tokens")}
                           if result.source == "local" else None)
        self.last_route = {
            "source": result.source,
            "language": result.lang,
            "intent": result.intent,
            "detection": result.metadata.get("detection"),
            "error": error,
        }

    # -- confirmation workflow (see brain/actions.py) -------------------

    def _request_confirmation(self, skill: str, arguments: dict) -> dict:
        if skill not in self.skills:
            return {"ok": False, "error": f"Unknown skill '{skill}'"}
        if self.pending_name is not None:
            return {"ok": False, "error": "confirm the user's name first; only one "
                                          "yes/no question can be pending"}
        if self.pending_action is not None:
            return {"ok": False, "error": "another action is already awaiting "
                                          "confirmation; ask about that one first"}
        action = PendingAction(skill=skill, arguments=dict(arguments),
                               user_id=self.current_user.user_id,
                               description=(self.plugins.describe(skill, arguments)
                                            or describe_action(skill, arguments)))
        self.pending_action = action
        audit("action.confirmation_requested", actor=actor_of(self.current_user),
              skill=skill, action_id=action.id)
        return {"ok": False, "status": "awaiting_confirmation",
                "message": f"Not done yet. Ask the user to confirm (yes/no) that you should "
                           f"{action.description}. It runs only if their next message is a yes."}

    def _cancel_pending_action(self, reason: str) -> None:
        action = self.pending_action
        if action is None:
            return
        self.pending_action = None
        audit("action.cancelled", actor=actor_of(self.current_user), skill=action.skill,
              action_id=action.id, reason=reason)

    def _resolve_pending_action(self, user_text: str) -> None:
        """The speaker's message right after a confirmation request decides it."""
        self._action_note = None
        self._action_directive = None
        action = self.pending_action
        if action is None:
            return
        if action.user_id != self.current_user.user_id:
            self._cancel_pending_action("speaker_changed")
            return
        self.pending_action = None
        actor = actor_of(self.current_user)
        desc = action.description
        slots = {"action": desc}
        answer = parse_confirmation(user_text)

        if answer is True and action.expired():
            audit("action.expired", outcome="denied", actor=actor, skill=action.skill,
                  action_id=action.id)
            self._action_note = (f"The user said yes to: {desc}, but the request had expired, "
                                 f"so it was NOT done. Tell them briefly; they can ask again.")
            self._action_directive = {"intent": "action_expired", "slots": slots}
        elif answer is True:
            self._execute_confirmed(action)
        elif answer is False:
            audit("action.cancelled", actor=actor, skill=action.skill,
                  action_id=action.id, reason="declined")
            self._action_note = (f"The user declined, so you did NOT {desc}. "
                                 f"Acknowledge it briefly.")
            self._action_directive = {"intent": "action_cancelled", "slots": slots}
        else:
            audit("action.cancelled", actor=actor, skill=action.skill,
                  action_id=action.id, reason="superseded")
            self._action_note = (f"You had asked the user to confirm that you would {desc}, "
                                 f"but they didn't say yes, so it was NOT done and is no "
                                 f"longer pending. Respond to what they said now; only call "
                                 f"the skill again if they ask for it again.")

    def _execute_confirmed(self, action: PendingAction) -> None:
        actor = actor_of(self.current_user)
        slots = {"action": action.description}
        # Re-check at execution time: the speaker's tier may have changed.
        perm = check_permission(action.skill, self.current_user.auth_status, confirmed=True)
        if not perm.allowed:
            audit("permission.denied", outcome="denied", actor=actor, skill=action.skill,
                  reason=perm.reason, action_id=action.id)
            self._action_note = f"The user confirmed, but {action.description} is not permitted: {perm.reason}"
            self._action_directive = {"intent": "action_denied",
                                      "slots": {**slots, "error": perm.reason}}
            return
        skill_fn = self.skills.get(action.skill)
        try:
            result = (skill_fn(**action.arguments) if skill_fn
                      else {"ok": False, "error": f"Unknown skill '{action.skill}'"})
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        ok = bool(isinstance(result, dict) and result.get("ok"))
        audit("action.executed" if ok else "action.failed", outcome="ok" if ok else "error",
              actor=actor, skill=action.skill, action_id=action.id)
        self._action_note = (f"The user confirmed, and you performed: {action.description}. "
                             f"Result: {json.dumps(result, ensure_ascii=False)}. "
                             f"Report the outcome briefly.")
        if ok:
            self._action_directive = {"intent": "action_done", "slots": slots}
        else:
            error = result.get("error", "unknown error") if isinstance(result, dict) else str(result)
            self._action_directive = {"intent": "action_failed", "slots": {**slots, "error": error}}

    def _call_model(self, user_text: str, system: str) -> str:
        prev_id = self.current_user.get_state(_INTERACTION_KEY)
        kwargs = dict(
            model=self.model,
            input=user_text,
            tools=self.tools,
            system_instruction=system,
        )
        if prev_id:
            kwargs["previous_interaction_id"] = prev_id

        t0 = time.monotonic()
        interaction = self.client.interactions.create(**kwargs)
        t1 = time.monotonic()
        print(f"[timing] first call: {t1 - t0:.2f}s, stop reason: "
              f"{'tool_use' if any(s.type == 'function_call' for s in interaction.steps) else 'text'}")
        print(f"[state] user={self.current_user.key} trust={self.last_trust} emotion={self.last_emotion}")
        call_count = 1

        while True:
            fc_steps = [s for s in interaction.steps if s.type == "function_call"]
            if not fc_steps:
                break

            results_input = []
            for step in fc_steps:
                # Permission check happens here, at the point of
                # execution, independent of trust_level computed
                # above. This is the actual enforcement of "trust !=
                # permission" — see brain/permission.py docstring.
                # Skills that need approval don't run now: they become
                # the pending action, decided by the speaker's next
                # message (_resolve_pending_action).
                perm = check_permission(step.name, self.current_user.auth_status)
                if not perm.allowed:
                    audit("permission.denied", outcome="denied",
                          actor=actor_of(self.current_user), skill=step.name,
                          reason=perm.reason)
                    result = {"ok": False, "error": perm.reason}
                elif perm.requires_confirmation:
                    result = self._request_confirmation(step.name, dict(step.arguments or {}))
                else:
                    skill_fn = self.skills.get(step.name)
                    result = (
                        skill_fn(**step.arguments)
                        if skill_fn
                        else {"ok": False, "error": f"Unknown skill '{step.name}'"}
                    )
                results_input.append({
                    "type": "function_result",
                    "name": step.name,
                    "call_id": step.id,
                    "result": [{"type": "text", "text": json.dumps(result)}],
                })

            tN = time.monotonic()
            interaction = self.client.interactions.create(
                model=self.model,
                previous_interaction_id=interaction.id,
                tools=self.tools,
                system_instruction=system,
                input=results_input,
            )
            tN1 = time.monotonic()
            call_count += 1
            print(f"[timing] tool-result call #{call_count}: {tN1 - tN:.2f}s")

        print(f"[timing] total: {time.monotonic() - t0:.2f}s across {call_count} API call(s)")

        final_text = interaction.output_text
        self.current_user.set_state(_INTERACTION_KEY, interaction.id)
        return final_text
