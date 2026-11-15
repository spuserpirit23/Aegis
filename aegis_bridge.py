import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from brain import bridge_auth
from brain.audit import actor_of, audit, get_audit_log
from brain.emotion_context import ResponseEmotionContext
from brain.face import face_state
from brain.identity import IdentityVerificationRequired
from brain.permission import GUEST_POLICY, allowed_skills, policy_table
from brain.planner import Planner, TOOLS
from brain.trust import trust_breakdown
from hal.interfaces import Heard
from voice.tts import speak, tts_status
from voice.stt import (LISTEN_TIMEOUT_SECONDS, PHRASE_TIME_LIMIT_SECONDS, listen_detailed,
                       microphone_status, stt_locale)


MAX_BODY_BYTES = 64 * 1024
# Built-in web client (web_ui/index.html), served by the bridge at /ui/.
WEB_UI_DIR = Path(__file__).resolve().parent / "web_ui"
_STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".png": "image/png",
                 ".svg": "image/svg+xml", ".ico": "image/x-icon", ".webp": "image/webp",
                 ".jpg": "image/jpeg", ".woff2": "font/woff2"}


def resolve_web_file(rel_path: str) -> Path | None:
    """Map a /ui/<rel_path> request to a file strictly inside web_ui/.
    None for traversal attempts, unknown types, directories and misses."""
    candidate = (WEB_UI_DIR / (rel_path or "index.html")).resolve()
    try:
        inside = candidate.is_relative_to(WEB_UI_DIR.resolve())
    except ValueError:  # different drive on Windows
        return None
    if not inside or candidate.suffix.lower() not in _STATIC_TYPES or not candidate.is_file():
        return None
    return candidate
_AUTH_AUDIT_INTERVAL_S = 60.0
# Enumerating audio devices is slow, so /state reports a cached result that is
# refreshed in the background at most this often.
_MIC_STATUS_TTL_S = 30.0
TTS_ENGINE = "pyttsx3 SAPI5"


class AegisBridge:
    def __init__(self, planner: Planner, host: str = "127.0.0.1", port: int = 8765,
                 token: str | None = None, embodiment=None):
        self.planner = planner
        # hal.Embodiment: speech goes through its devices. None = the desktop
        # voice modules imported above (the original behaviour).
        self.embodiment = embodiment
        self.host = host
        self.port = port
        # Required on every HTTP request (see brain/bridge_auth.py). None only
        # for in-process use (tests calling methods directly); create_server()
        # always sets one.
        self.token = token
        self.allowed_origins = bridge_auth.allowed_origins()
        self._auth_audit_last: dict[tuple, float] = {}
        self.lock = threading.Lock()
        # Serializes whole turns (planner call + speech) so overlapping
        # requests queue instead of interleaving state or talking over
        # each other. The planner also holds its own lock per turn.
        self._turn_lock = threading.Lock()
        # Set by POST /shutdown (`aegis stop`); the UI loop watches it.
        self.shutdown_requested = threading.Event()
        self._inflight = 0
        self.reply = "Aegis is ready."
        self.status = "ready"

        # Analytics and runtime telemetry (all measured, nothing asserted)
        self.start_time = time.time()
        self.total_requests = 0
        self.failed_requests = 0
        self.last_error = ""
        self.last_latency_ms = 0.0
        self.last_ui_poll = None  # time.time() of the last GET /state

        # Voice listening state
        self._listen_status = "idle"   # idle | listening | transcribing | done | error
        self._listen_text = ""
        self._listen_error = ""
        self._listen_error_kind = ""
        self._listen_started_at = None  # time.monotonic() when capture began
        self._listen_level = 0.0        # measured input level of the last chunk, 0..1
        self._listen_peak = 0.0         # decaying peak, so short syllables stay visible
        self._speech_detected = False   # any chunk above the recogniser threshold

        # Microphone availability, probed off the request path (see _mic_status).
        self.mic_probe = self._default_mic_probe()
        self._mic_lock = threading.Lock()
        self._mic_info = "checking microphone..."
        self._mic_checked_at = None
        self._mic_refreshing = False

    # ------------------------------------------------------------ voice devices

    def _default_mic_probe(self):
        if self.embodiment is None:
            return microphone_status
        mic = self.embodiment.speech_in
        return mic.status if mic is not None else (lambda: "no microphone in this embodiment")

    def _speak(self, text: str, language: str | None) -> None:
        if self.embodiment is None:
            speak(text, language=language)
        elif self.embodiment.speech_out is not None:
            self.embodiment.speech_out.speak(text, language)

    def _listen(self, status_cb, level_cb):
        if self.embodiment is None:
            return listen_detailed(status_callback=status_cb,
                                   language=stt_locale(self.planner.last_language),
                                   level_callback=level_cb)
        mic = self.embodiment.speech_in
        if mic is None:
            return Heard(False, error="this embodiment has no microphone",
                         error_kind="unavailable")
        return mic.listen(self.planner.last_language, on_status=status_cb, on_level=level_cb)

    def _tts_status(self) -> dict:
        if self.embodiment is None:
            return tts_status()
        out = self.embodiment.speech_out
        return out.status() if out is not None else {"status": "NONE",
                                                     "detail": "this embodiment has no speaker"}

    def _tts_engine(self) -> str:
        if self.embodiment is None:
            return TTS_ENGINE
        out = self.embodiment.speech_out
        return out.info.name if out is not None else "none"

    def version_state(self) -> dict:
        import aegis
        return {"version": aegis.__version__, "release": aegis.RELEASE_NAME,
                "api_versions": dict(aegis.API_VERSIONS)}

    def embodiment_state(self) -> dict:
        if self.embodiment is None:
            return {"name": "desktop (legacy)", "capabilities": ["voice.input", "voice.output"],
                    "devices": {}, "simulated": False}
        return self.embodiment.status()

    def _get_active_user(self):
        # Read-only: never creates or selects a bucket as a side effect.
        return self.planner.current_user

    # ------------------------------------------------------------ health

    def _emotion_context(self) -> ResponseEmotionContext:
        return getattr(self.planner, "emotion_context", None) or ResponseEmotionContext.baseline(
            getattr(self.planner, "last_emotion", "neutral"))

    def _refresh_mic_status(self) -> None:
        try:
            info = self.mic_probe()
        except Exception as exc:  # a failing probe is itself the status
            info = f"microphone check failed: {exc}"
        with self._mic_lock:
            self._mic_info = info
            self._mic_checked_at = time.monotonic()
            self._mic_refreshing = False

    def _mic_status(self, fresh: bool = False) -> str:
        """Last microphone probe result. Never blocks a request unless
        ``fresh``; a missing or stale result triggers a background re-probe."""
        if fresh:
            self._refresh_mic_status()
        with self._mic_lock:
            checked = self._mic_checked_at
            stale = checked is None or time.monotonic() - checked > _MIC_STATUS_TTL_S
            if stale and not self._mic_refreshing:
                self._mic_refreshing = True
                threading.Thread(target=self._refresh_mic_status, daemon=True).start()
            return self._mic_info

    def _stt_health(self, fresh: bool = False) -> dict:
        info = self._mic_status(fresh)
        if info.startswith("microphone ready"):
            status = "READY"
        elif info.startswith("checking"):
            status = "CHECKING"
        else:
            status = "UNAVAILABLE"
        return {"status": status, "detail": info}

    def _llm_health(self) -> dict:
        """Cloud model row. A local-model failure is reported by _local_health()."""
        info = self.planner.provider_info()
        replies = info["model_replies"]
        cloud_error = getattr(self.planner, "last_backend_errors", {}).get("cloud")
        if not info["configured"]:
            status, detail = "NOT CONFIGURED", f"no {info['api_key_env']}; cloud fallback is off"
        elif cloud_error:
            status, detail = "ERROR (offline fallback used)", cloud_error
        elif self.last_error and self.failed_requests:
            status, detail = "ERROR", self.last_error
        elif replies:
            status, detail = "OK", f"{replies} model repl{'y' if replies == 1 else 'ies'}"
        else:
            status, detail = "CONFIGURED (untested)", "no model reply yet"
        return {"status": status, "detail": detail,
                "provider": info["provider"], "model": info["model"]}

    def _local_health(self) -> dict:
        """Local SLM row: measured from the model manager, never assumed."""
        info = self.planner.provider_info()
        local = info.get("local")
        if local is None:
            return {"status": "DISABLED", "detail": "AEGIS_LOCAL_MODELS=0 or bad config",
                    "loaded": None}
        usable = [n for n, m in local["models"].items() if m["unavailable"] is None]
        error = getattr(self.planner, "last_backend_errors", {}).get("local")
        if not local["runtime_installed"]:
            status, detail = "NOT INSTALLED", "llama-cpp-python is not installed"
        elif not usable:
            reasons = {n: m["unavailable"] for n, m in local["models"].items()}
            status, detail = "UNAVAILABLE", str(reasons)
        elif error:
            status, detail = "ERROR (fell back)", error
        elif info.get("local_replies"):
            replies = info["local_replies"]
            status, detail = "OK", f"{replies} local repl{'y' if replies == 1 else 'ies'}"
        else:
            status, detail = "READY (untested)", f"usable: {', '.join(usable)}"
        return {"status": status, "detail": detail, "loaded": local["loaded"],
                "available_ram_mb": local["available_ram_mb"],
                "last_reply": info.get("last_local")}

    def health(self) -> dict:
        """Measured status of each subsystem, cheap enough for every /state poll."""
        tts = self._tts_status()
        return {
            "bridge": {"status": "ONLINE", "detail": "answered this request"},
            "llm": self._llm_health(),
            "stt": self._stt_health(),
            "tts": {"status": tts["status"], "detail": tts["detail"]},
        }

    def model_summary(self) -> dict:
        info = self.planner.provider_info()
        return {key: info[key] for key in
                ("provider", "model", "configured", "active_backend", "last_reply_source")}

    # ------------------------------------------------------------- views

    def state(self) -> dict:
        user = self._get_active_user()
        trust = trust_breakdown(user)
        ctx = self._emotion_context()
        return {
            "reply": self.reply,
            "status": self.status,
            "emotion": getattr(self.planner, "last_emotion", "neutral").upper(),
            "emotion_tendency": ctx.aegis.tendency,
            "emotion_intensity": round(ctx.aegis.intensity, 3),
            "face": face_state(ctx, self.status),
            "trust": trust.level.upper(),
            "trust_score": trust.percent,
            "user": user.display_name,
            "user_id": user.user_id,
            "auth_status": str(user.auth_status),
            "pending_name": self.planner.pending_name,
            "pending_action": (self.planner.pending_action.to_dict()
                               if self.planner.pending_action else None),
            "language": self.planner.last_language,
            "reply_source": self.planner.last_route.get("source"),
            "last_latency_ms": round(self.last_latency_ms, 1),
            "is_listening": self._listen_status in ("listening", "transcribing"),
            "listen_status": self._listen_status,
            "health": self.health(),
            "model": self.model_summary(),
        }

    def listen_state(self) -> dict:
        with self.lock:
            elapsed = (None if self._listen_started_at is None
                       else round(time.monotonic() - self._listen_started_at, 2))
            peak = self._listen_peak
            self._listen_peak *= 0.6  # decays between polls
            return {
                "listen_status": self._listen_status,
                "text": self._listen_text,
                "error": self._listen_error,
                "error_kind": self._listen_error_kind,
                "is_listening": self._listen_status in ("listening", "transcribing"),
                "input_level": round(self._listen_level, 3),
                "input_peak": round(peak, 3),
                "speech_detected": self._speech_detected,
                "elapsed_s": elapsed,
                "timeout_s": LISTEN_TIMEOUT_SECONDS,
                "phrase_limit_s": PHRASE_TIME_LIMIT_SECONDS,
            }

    def memory_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            all_users = self.planner.memory.known_users()
            return {
                "active_user": user.display_name,
                "active_user_key": user.key,
                "active_user_id": user.user_id,
                "auth_status": str(user.auth_status),
                "is_guest": user.is_guest,
                "persistent": not user.is_guest,
                "pending_name": self.planner.pending_name,
                "known_users": all_users,
                "facts": {k: v for k, v in user.facts.items() if not k.startswith("_")},
                "turn_count": len(user.turns),
                "recent_turns": user.recent()[-6:],
                "total_users": len(all_users),
                "storage_file": str(self.planner.memory.path),
                "storage_exists": self.planner.memory.path.exists(),
            }

    def trust_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            t = trust_breakdown(user)
            return {
                "user": user.display_name,
                "trust_level": t.level.upper(),
                "score": t.score,
                "scaled_score": t.percent,
                "turn_count": t.turn_count,
                "is_guest": t.is_guest,
                "auth_status": t.auth_status,
                "relationship_confirmed": t.identity_confirmed,
                "identity_basis": {
                    "guest": "guest (unidentified)",
                    "claimed": "self-declared, confirmed in conversation (not verified)",
                    "verified": f"verified ({user.verified_by})",
                }.get(t.auth_status, t.auth_status),
                "capped": t.capped,
                "points_breakdown": {
                    "known_relationship": t.known_relationship,
                    "interaction_history": t.interaction_history,
                    "correction_penalty": t.correction_penalty,
                },
                "reason": t.reason,
                "allowed_skills": allowed_skills(user.auth_status),
            }

    def emotion_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            last_text = ""
            for turn in reversed(user.turns):
                if turn.get("role") == "user":
                    last_text = turn.get("content", "")
                    break
            ctx = self._emotion_context()
            aegis, observed = ctx.aegis, ctx.user
            valence_score = round(aegis.valence, 3)
            valence = "POSITIVE" if valence_score > 0.15 else ("NEGATIVE" if valence_score < -0.15 else "NEUTRAL")
            return {
                "emotion": aegis.tendency.upper(),
                "intensity": round(aegis.intensity, 3),
                "last_user_input": last_text,
                "valence": valence,
                "valence_score": valence_score,
                "arousal": round(aegis.arousal, 3),
                "dominance": round(aegis.dominance, 3),
                "confidence": round(aegis.confidence, 3),
                "secondary": {k: round(v, 3) for k, v in aegis.secondary.items()},
                "source": aegis.source,
                # This turn's evidence (unchanged meaning from before the typed context).
                "user_emotion": observed.turn_emotion if observed else None,
                "user_valence": (round(observed.turn_valence, 3)
                                 if observed and observed.turn_valence is not None else None),
                "context": ctx.to_dict(),
                "provider": getattr(self.planner.emotion_engine, "provider_name", None),
            }

    def emotion_debug_state(self) -> dict:
        """Return bounded state history and event names for UI/debug tooling."""
        with self.lock:
            user = self._get_active_user()
            entity = f"user:{user.key}"
            engine = self.planner.emotion_engine

            def serialise(value):
                if hasattr(value, "to_dict"):
                    return value.to_dict()
                if isinstance(value, dict):
                    return {key: serialise(item) for key, item in value.items()}
                if isinstance(value, list):
                    return [serialise(item) for item in value]
                return value

            return {
                "entity": entity,
                "user_history": [state.to_dict() for state in engine.history(entity)],
                "aegis_history": [state.to_dict() for state in engine.history("aegis")],
                "events": [serialise(event) for event in engine.events()],
                "bus_events": [serialise(event) for event in self.planner.event_bus.events()],
            }

    def analytics_state(self) -> dict:
        with self.lock:
            uptime_sec = int(time.time() - self.start_time)
            mins, secs = divmod(uptime_sec, 60)
            hrs, mins = divmod(mins, 60)
            users_data = self.planner.memory.data.get("users", {})
            total_turns = sum(len(u.get("turns", [])) for u in users_data.values())
            total_facts = sum(len(u.get("facts", {})) for u in users_data.values())
            return {
                "uptime_seconds": uptime_sec,
                "uptime_formatted": f"{hrs:02d}:{mins:02d}:{secs:02d}",
                "total_requests": self.total_requests,
                "failed_requests": self.failed_requests,
                "last_error": self.last_error,
                "in_flight": self._inflight,
                "last_latency_ms": round(self.last_latency_ms, 1),
                "total_turns": total_turns,
                "total_facts_stored": total_facts,
                "fallback_mode": self.planner.uses_fallback,
                "model": self.planner.model,
                "llm": self.planner.provider_info(),
            }

    def integrations_state(self) -> dict:
        stt = self._stt_health(fresh=True)  # outside the lock: probing is slow
        with self.lock:
            ui_age = None if self.last_ui_poll is None else round(time.time() - self.last_ui_poll, 1)
            llm = self._llm_health()
            provider = self.planner.provider_info()
            tts = self._tts_status()
            return {
                "python_bridge": {
                    "status": "ONLINE",  # true by construction: it answered
                    "endpoint": f"http://{self.host}:{self.port}",
                    "active_threads": threading.active_count(),
                },
                "llm": {
                    "status": llm["status"],
                    "detail": llm["detail"],
                    "provider": provider["provider"],
                    "model": provider["model"],
                    "model_source": provider["model_source"],
                    "backends": provider["backends"],
                    "last_reply_source": provider["last_reply_source"],
                    "last_error": (getattr(self.planner, "last_backend_errors", {}).get("cloud")
                                   or self.last_error),
                },
                "local_llm": {**self._local_health(),
                              "models": (provider.get("local") or {}).get("models")},
                "speech_stt": {
                    "status": stt["status"],
                    "detail": stt["detail"],
                    "locale": stt_locale(self.planner.last_language),
                },
                "speech_tts": {
                    "status": tts["status"],
                    "engine": self._tts_engine(),
                    "detail": tts["detail"],
                },
                "godot_frontend": {
                    "status": ("NOT SEEN" if ui_age is None
                               else "CONNECTED" if ui_age < 5 else "STALE"),
                    "last_poll_seconds_ago": ui_age,
                },
                "skills": {
                    name: ("ENABLED" if name in allowed_skills(self._get_active_user().auth_status)
                           else "BLOCKED BY PERMISSION")
                    for name in self.planner.skills
                },
            }

    def tools_state(self) -> dict:
        with self.lock:
            tools_list = []
            for t in getattr(self.planner, "tools", TOOLS):
                fn = t.get("name", "")
                desc = t.get("description", "")
                params = t.get("parameters", {})
                tools_list.append({
                    "name": fn,
                    "description": desc,
                    "parameters": params.get("properties", {}),
                    "required": params.get("required", []),
                })
            return {
                "registered_skills": list(self.planner.skills.keys()),
                "allowed_skills": allowed_skills(self._get_active_user().auth_status),
                "permission_policy": policy_table(),
                "tools": tools_list,
                "plugins": self.plugins_state()["plugins"],
            }

    def plugins_state(self) -> dict:
        registry = getattr(self.planner, "plugins", None)
        if registry is None:
            return {"enabled": False, "plugins": {}}
        return registry.status()

    def settings_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            provider = self.planner.provider_info()
            return {
                "active_user": user.display_name,
                "bridge_url": f"http://{self.host}:{self.port}",
                "provider": provider["provider"],
                "model": provider["model"],
                "model_source": provider["model_source"],
                "model_configured": provider["configured"],
                "api_key_env": provider["api_key_env"],
                "reply_backends": provider["backends"],
                "emotion_provider": provider["emotion_provider"],
                "language": self.planner.last_language,
                "stt_locale": stt_locale(self.planner.last_language),
                "stt_timeout_s": LISTEN_TIMEOUT_SECONDS,
                "stt_phrase_limit_s": PHRASE_TIME_LIMIT_SECONDS,
                "tts_engine": self._tts_engine(),
                "tts_status": self._tts_status()["status"],
            }

    def identity_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            return {
                "identity": user.identity.to_dict(),
                "pending_name": self.planner.pending_name,
                "protected_methods": ([] if user.is_guest
                                      else self.planner.protected_methods(user.display_name)),
                "available_methods": self.planner.verifiers.methods(),
                "guest_policy": GUEST_POLICY,
                "permission_policy": policy_table(),
            }

    def audit_state(self, limit: int = 50) -> dict:
        return {"entries": get_audit_log().tail(limit)}

    def audit_auth_failure(self, reason: str, path: str, client: str) -> None:
        """Audit a rejected request, at most once a minute per (reason, path,
        client) so a misconfigured poller can't flood the log."""
        key = (reason, path, client)
        now = time.monotonic()
        with self.lock:
            last = self._auth_audit_last.get(key)
            if last is not None and now - last < _AUTH_AUDIT_INTERVAL_S:
                return
            self._auth_audit_last[key] = now
        audit("bridge.request_denied", outcome="denied", actor=None,
              reason=reason, path=path, client=client)

    def history_state(self) -> dict:
        with self.lock:
            user = self._get_active_user()
            return {
                "user": user.display_name,
                "turns": user.turns,
            }

    def respond(self, text: str) -> None:
        with self.lock:
            self._inflight += 1
            self.status = "thinking"
            self.total_requests += 1
        try:
            with self._turn_lock:
                with self.lock:
                    self.status = "thinking"
                t0 = time.monotonic()
                try:
                    reply = self.planner.respond(text)
                except Exception as error:
                    with self.lock:
                        self.failed_requests += 1
                        self.last_error = f"{type(error).__name__}: {error}"
                        self.reply = f"I hit an error: {error}"
                    return
                lat = (time.monotonic() - t0) * 1000.0
                with self.lock:
                    self.reply = reply
                    self.status = "speaking"
                    self.last_latency_ms = lat
                    self.last_error = ""
                self._speak(reply, self.planner.last_language)
        finally:
            with self.lock:
                self._inflight -= 1
                self.status = "thinking" if self._inflight else "ready"

    def reset(self) -> None:
        """Clear all conversation state: planner turns/interaction chain/
        pending identity/emotion, plus the bridge's reply and voice state."""
        with self._turn_lock:
            self.planner.reset_conversation()
            with self.lock:
                self.reply = "Aegis conversation reset."
                self.status = "ready"
                self.last_error = ""
                self._clear_listen_state()

    def _clear_listen_state(self, status: str = "idle") -> None:
        # Caller holds self.lock.
        self._listen_status = status
        self._listen_text = ""
        self._listen_error = ""
        self._listen_error_kind = ""
        self._listen_level = 0.0
        self._listen_peak = 0.0
        self._speech_detected = False
        self._listen_started_at = None

    def start_listening(self) -> tuple[bool, str]:
        """Start voice capture in a background thread.

        Returns (started, reason). Refuses while already listening, and while
        Aegis is speaking or still answering: the microphone would pick up its
        own voice, or the new transcript would queue behind the current turn."""
        with self.lock:
            if self._listen_status in ("listening", "transcribing"):
                return False, "already listening"
            if self.status == "speaking":
                return False, "aegis is speaking"
            if self.status == "thinking":
                return False, "aegis is still answering"
            self._clear_listen_state("listening")
            self._listen_started_at = time.monotonic()
            self.status = "listening"

        threading.Thread(target=self._listen_worker, daemon=True).start()
        return True, ""

    def stop_listening(self) -> None:
        """Cancel / reset listening state back to idle."""
        with self.lock:
            self._clear_listen_state()
            if self.status in ("listening", "transcribing"):
                self.status = "ready"

    def _on_input_level(self, level: float, speech: bool) -> None:
        with self.lock:
            if self._listen_status != "listening":
                return
            self._listen_level = level
            self._listen_peak = max(self._listen_peak, level)
            if speech:
                self._speech_detected = True

    def _listen_worker(self) -> None:
        """Runs in a background thread — voice.stt blocks while capturing audio."""
        def _status_cb(st: str):
            with self.lock:
                if self._listen_status not in ("listening", "transcribing"):
                    return
                if st == "transcribing":
                    self._listen_status = "transcribing"
                    self._listen_level = 0.0
                    self.status = "transcribing"

        try:
            result = self._listen(_status_cb, self._on_input_level)
            with self.lock:
                if self._listen_status not in ("listening", "transcribing"):
                    return  # was cancelled
                self._listen_level = 0.0
                if result.ok:
                    self._listen_text = result.text
                    self._listen_status = "done"
                else:
                    self._listen_error = result.error or "No speech detected"
                    self._listen_error_kind = result.error_kind or "no_speech"
                    self._listen_status = "error"
                self.status = "ready"
        except Exception as exc:
            with self.lock:
                self._listen_error = str(exc)
                self._listen_error_kind = "internal"
                self._listen_status = "error"
                self.status = "ready"

    def voice_respond(self, text: str) -> None:
        """Reset listen state then run the normal respond flow."""
        with self.lock:
            self._clear_listen_state()
        self.respond(text)


class _Handler(BaseHTTPRequestHandler):
    bridge: AegisBridge

    # ------------------------------------------------------------ plumbing

    def _cors_headers(self) -> None:
        # No wildcard: echo the Origin only if it is explicitly allowed.
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if origin and origin in self.bridge.allowed_origins:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.send_header("Vary", "Origin")

    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _path(self) -> str:
        return self.path.split("?")[0]

    def _deny(self, status: int, reason: str) -> None:
        self.bridge.audit_auth_failure(reason, self._path(), self.client_address[0])
        self._send_json({"error": reason}, status)

    def _authorize(self) -> bool:
        """Host check (DNS rebinding), Origin check (browsers), then bearer
        token. Returns False after sending the error response."""
        port = self.server.server_address[1]
        if not bridge_auth.host_header_allowed(self.headers.get("Host"), port):
            self._deny(403, "host not allowed")
            return False
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if origin and origin not in self.bridge.allowed_origins:
            self._deny(403, "origin not allowed")
            return False
        if self.bridge.token is None:
            return True
        if not bridge_auth.token_matches(self.bridge.token, self.headers.get("Authorization")):
            self._deny(401, "missing or invalid bridge token")
            return False
        return True

    def _serve_static(self, path: str) -> None:
        """The web client's own files. No token (the page holds no secrets and
        is how the person reaches Aegis in the first place); the Host check
        still blocks DNS-rebinding, and every API call it makes needs the
        bearer token as usual."""
        port = self.server.server_address[1]
        if not bridge_auth.host_header_allowed(self.headers.get("Host"), port):
            self._deny(403, "host not allowed")
            return
        if path in ("/", "/ui"):  # /ui/ so relative asset paths resolve
            self.send_response(302)
            self.send_header("Location", "/ui/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        file = resolve_web_file(path[len("/ui/"):])
        if file is None:
            self._send_json({"error": "not found"}, 404)
            return
        body = file.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", _STATIC_TYPES[file.suffix.lower()])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict | None:
        """Parse a JSON object body, or send 400/413 and return None."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0:
            self._send_json({"error": "invalid Content-Length"}, 400)
            return None
        if length > MAX_BODY_BYTES:
            self.close_connection = True  # unread body would desync keep-alive
            self._send_json({"error": "request body too large"}, 413)
            return None
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._send_json({"error": "invalid JSON"}, 400)
            return None
        if not isinstance(payload, dict):
            self._send_json({"error": "expected a JSON object"}, 400)
            return None
        return payload

    # -------------------------------------------------------------- routes

    def do_OPTIONS(self) -> None:
        origin = (self.headers.get("Origin") or "").rstrip("/")
        port = self.server.server_address[1]
        if (not bridge_auth.host_header_allowed(self.headers.get("Host"), port)
                or origin not in self.bridge.allowed_origins):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(204)
        self._cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = self._path()
        if path == "/" or path == "/ui" or path.startswith("/ui/"):
            self._serve_static(path)
            return
        if not self._authorize():
            return
        if path == "/state":
            with self.bridge.lock:
                self.bridge.last_ui_poll = time.time()
                payload = self.bridge.state()
            self._send_json(payload)
        elif path == "/listen_status":
            self._send_json(self.bridge.listen_state())
        elif path == "/memory":
            self._send_json(self.bridge.memory_state())
        elif path == "/trust":
            self._send_json(self.bridge.trust_state())
        elif path == "/emotion":
            self._send_json(self.bridge.emotion_state())
        elif path in ("/emotion/debug", "/emotion/history"):
            self._send_json(self.bridge.emotion_debug_state())
        elif path == "/analytics":
            self._send_json(self.bridge.analytics_state())
        elif path == "/integrations":
            self._send_json(self.bridge.integrations_state())
        elif path == "/version":
            self._send_json(self.bridge.version_state())
        elif path == "/embodiment":
            self._send_json(self.bridge.embodiment_state())
        elif path == "/plugins":
            self._send_json(self.bridge.plugins_state())
        elif path == "/tools":
            self._send_json(self.bridge.tools_state())
        elif path == "/settings":
            self._send_json(self.bridge.settings_state())
        elif path == "/identity":
            self._send_json(self.bridge.identity_state())
        elif path == "/audit":
            self._send_json(self.bridge.audit_state())
        elif path in ("/conversation/history", "/history"):
            self._send_json(self.bridge.history_state())
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if not self._authorize():
            return
        path = self._path()
        if path == "/respond":
            self._handle_respond()
        elif path == "/listen":
            self._handle_listen()
        elif path == "/listen_cancel":
            self.bridge.stop_listening()
            self._send_json({"cancelled": True})
        elif path == "/voice_respond":
            self._handle_voice_respond()
        elif path == "/settings":
            self._handle_settings_post()
        elif path == "/reset":
            self._handle_reset()
        elif path == "/identity/verify":
            self._handle_identity_verify()
        elif path == "/shutdown":
            self._handle_shutdown()
        elif path == "/identity/sign_out":
            self._handle_sign_out()
        else:
            self._send_json({"error": "not found"}, 404)

    def _handle_respond(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        text = str(payload.get("text", "")).strip()
        if not text:
            self._send_json({"error": "text cannot be empty"}, 400)
            return
        threading.Thread(target=self.bridge.respond, args=(text,), daemon=True).start()
        self._send_json({"accepted": True})

    def _handle_listen(self) -> None:
        started, reason = self.bridge.start_listening()
        if started:
            self._send_json({"started": True})
        else:
            self._send_json({"started": False, "reason": reason})

    def _handle_voice_respond(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        text = str(payload.get("text", "")).strip()
        if not text:
            self._send_json({"error": "text cannot be empty"}, 400)
            return
        threading.Thread(
            target=self.bridge.voice_respond, args=(text,), daemon=True
        ).start()
        self._send_json({"accepted": True})

    def _handle_settings_post(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        new_user = payload.get("user")
        if new_user and isinstance(new_user, str) and new_user.strip():
            # Choosing a profile in settings gives a *claimed* identity, the
            # same as confirming a name in conversation. Protected profiles
            # need POST /identity/verify instead.
            try:
                self.bridge.planner.set_user(new_user.strip(), via="settings")
            except IdentityVerificationRequired as exc:
                self._send_json({"error": "verification required", "user": exc.display_name,
                                 "methods": exc.methods}, 403)
                return
        audit("settings.update", actor=actor_of(self.bridge.planner.current_user),
              fields=sorted(payload))
        self._send_json({"success": True, "settings": self.bridge.settings_state()})

    def _handle_reset(self) -> None:
        self.bridge.reset()
        self._send_json({"success": True, "message": "Conversation state reset."})

    def _handle_identity_verify(self) -> None:
        payload = self._read_json()
        if payload is None:
            return
        user = payload.get("user")
        method = payload.get("method", "pin")
        secret = payload.get("secret")
        if not (isinstance(user, str) and user.strip() and isinstance(method, str)
                and isinstance(secret, str) and secret):
            self._send_json({"error": "expected JSON with user, method and secret"}, 400)
            return
        result = self.bridge.planner.verify_identity(user.strip(), method, secret)
        if result.ok:
            self._send_json({"verified": True, "identity": self.bridge.identity_state()["identity"]})
            return
        status = 429 if result.retry_after_s else 403
        body = {"verified": False, "error": result.reason}
        if result.retry_after_s:
            body["retry_after_s"] = result.retry_after_s
        self._send_json(body, status)

    def _handle_shutdown(self) -> None:
        audit("bridge.shutdown_requested", actor=actor_of(self.bridge.planner.current_user))
        self._send_json({"shutting_down": True})
        self.bridge.shutdown_requested.set()

    def _handle_sign_out(self) -> None:
        self.bridge.planner.sign_out()
        self._send_json({"success": True, "identity": self.bridge.identity_state()["identity"]})

    def log_message(self, format: str, *args) -> None:
        return


def serve(planner: Planner, host: str = "127.0.0.1", port: int = 8765) -> None:
    server = create_server(planner, host, port)
    print(f"Aegis bridge online at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def create_server(planner: Planner, host: str = "127.0.0.1", port: int = 8765,
                  token: str | None = None, token_file=bridge_auth.DEFAULT_TOKEN_FILE,
                  allow_remote: bool = False, embodiment=None):
    """Build the bridge HTTP server.

    ``token`` defaults to bridge_auth.resolve_token(), which honours
    AEGIS_BRIDGE_TOKEN and otherwise mints a fresh one. The token is written
    to ``token_file`` (pass None to skip) so a hand-opened Godot can read it.
    Binding to a non-loopback address is refused unless ``allow_remote``."""
    if not allow_remote and not bridge_auth.is_loopback_host(host):
        raise ValueError(f"refusing to expose the Aegis bridge on non-loopback host {host!r}")
    if token is None:
        token = bridge_auth.resolve_token(token_file)
    elif token_file is not None:
        bridge_auth.write_token_file(token, token_file)
    bridge = AegisBridge(planner, host, port, token=token, embodiment=embodiment)
    handler = type("AegisRequestHandler", (_Handler,), {"bridge": bridge})
    server = ThreadingHTTPServer((host, port), handler)
    server.bridge = bridge
    bridge.port = server.server_address[1]
    # The built-in web client at /ui/ is same-origin: browsers still send an
    # Origin header on its POSTs, so the bridge's own origin is always allowed.
    bridge.allowed_origins |= {f"http://127.0.0.1:{bridge.port}",
                               f"http://localhost:{bridge.port}"}
    audit("bridge.started", actor=None, host=host, port=bridge.port)
    return server
