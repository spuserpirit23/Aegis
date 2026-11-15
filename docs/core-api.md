# Core API reference

This page lists the interfaces you can build on. **Stable** means: within
major version 1 of that API, changes are additive only (new optional fields,
new functions). **Internal** means anything not listed here; it can change at
any time. **Not implemented** marks parts of the designed Core API that don't
exist in code yet.

Import stable APIs from the public namespace; the internal module is where
the code lives today. Versions are in `aegis.API_VERSIONS`.

| Surface | Import from (public) | Internal module | Version | Status |
|---|---|---|---|---|
| Plugin and skill API | `aegis.plugins` | `plugins.api` | `API_VERSION = "1.0"` | Stable |
| Hardware interfaces | `aegis.hardware` | `hal.interfaces`, `hal` | 1.0 | Stable |
| Model provider interface | `aegis.models` | `generation.models.provider` | 1.0 | Stable |
| Settings | `aegis.config` | `core.settings` | 1.0 | Stable: `SETTINGS`, `load`, `apply` |
| Generation contract | — | `generation.backend` | 1.0 | Readable; adding backends needs a core change (below) |
| Conversation (UI-facing) | — | `Planner.respond`, `reset_conversation`, `close` | 1.0 | Stable |
| Bridge HTTP API | HTTP | `aegis_bridge.py` | 1 | Stable paths; fields only added |
| Events | — | `brain.event_bus.EventBus` | per topic | Stable for `emotion.*` (enforced by tests); others informational |
| Typed `TurnRequest` / `TurnResponse`, `StateSnapshot`, `AegisError`, DI container | — | — | — | **Not implemented** (designed in the Core API doc) |

## Compatibility rules

The full policy, including deprecation and data formats, is in
[versioning.md](versioning.md). In short:

1. A plugin or provider declares the API version it targets. Aegis loads it if
   the major versions match and its minor version isn't newer than Aegis's.
   Otherwise the plugin is rejected and reported, never crashing startup.
2. Data classes only gain fields that have defaults. Readers must ignore
   unknown fields in dicts, events and JSON.
3. A skill name is permanent: a breaking change needs a new name
   (`spotify_play_v2`).
4. Bridge paths are v1. A breaking change would get a `/v2/` prefix.

## `plugins.api`

```python
API_VERSION = "1.0"

@dataclass(frozen=True)
class PluginManifest:
    name: str                       # snake_case, 2-32 chars, unique
    version: str                    # the plugin's own semver
    api_version: str                # "1.0"
    description: str
    capabilities: frozenset[str] = frozenset()   # the most any skill may need
    config_defaults: Mapping[str, Any] = {}      # merged with plugins.yaml settings
    secrets: tuple[str, ...] = ()                # env var NAMES the plugin reads

class Plugin(ABC):
    manifest: ClassVar[PluginManifest]
    def configure(self, ctx: PluginContext) -> None      # validate; no I/O; raise PluginConfigError
    def start(self) -> None                              # acquire resources (optional)
    def stop(self) -> None                               # release; must not raise (optional)
    def health(self) -> Health                           # optional
    def active_capabilities(self) -> frozenset[str]      # what this config needs (default: all declared)
    @abstractmethod
    def skills(self) -> Sequence[SkillSpec]               # called after configure()

@dataclass
class PluginContext:
    plugin: str
    config: Mapping[str, Any]       # settings
    secrets: Mapping[str, str]      # only declared secrets that are set
    log: logging.Logger
    publish: Callable[[str, dict], None]     # events as "plugin.<name>.<topic>"
    clock: Callable[[], float]
    devices: Mapping[str, Any]      # embodiment hardware, limited to declared capabilities
    def setting(key, default=None); def secret(name, required=True); def device(role)

@dataclass(frozen=True)
class SkillSpec:
    name: str; description: str; parameters: Mapping   # JSON Schema "object"
    handler: Callable[..., Mapping]                    # returns {"ok": bool, ...}
    min_status: AuthStatus = CLAIMED                   # guest | claimed | verified
    requires_confirmation: bool = False
    describe: Callable[[Mapping], str] | None = None   # "pause Spotify"
    markers: tuple[str, ...] = ()                      # route matching turns to a tool-capable model
    capabilities: frozenset[str] = frozenset()         # subset of the manifest's
    timeout_s: float = 10.0

class PluginError(Exception); class PluginConfigError(PluginError); class SkillError(PluginError)
def ok(**fields) -> dict;  def fail(error, **fields) -> dict
```

## `hal.interfaces`

Every device has `info: DeviceInfo(name, kind, simulated, detail)`,
`start()`, `stop()` and `health() -> Health`.

| Protocol | Methods | Capability it gives an embodiment |
|---|---|---|
| `SpeechInput` | `listen(language, *, on_status, on_level) -> Heard`, `status() -> str` | `voice.input` |
| `SpeechOutput` | `speak(text, language) -> Spoken`, `status() -> dict` | `voice.output` |
| `MotionBase` | `move(direction, distance_cm) -> MoveResult`, `turn(degrees)`, `halt()`, `pose() -> dict` | `actuator.motion` |
| `Sensor` | `kind: str`, `read() -> Reading` | `sensor.<kind>` |
| `Switch` | `set(on)`, `state() -> bool \| None` | `actuator.switch` |
| `Expression` | `show(expression, intensity)` | `actuator.expression` |
| `UserInterface` | `run(conversation)`, `stop()` | — |
| `Conversation` | `respond(text) -> str`, `reset_conversation()`, `last_language` | (implemented by `Planner`) |

Data: `Reading(sensor, kind, value, unit, timestamp, ok, error, simulated)`,
`MoveResult(requested_cm, moved_cm, blocked, reason)`,
`Heard(ok, text, error, error_kind)`, `Spoken(ok, detail)`,
`Health(status, detail, metrics)`.

`hal` exports `load_embodiment(name_or_path)`, `build_embodiment(mapping, base_dir)`,
`available_profiles()` and `Embodiment` (`capabilities()`, `devices_for(caps)`,
`start()`, `stop()`, `status()`, `self_description`).

## `generation.models.provider`

```python
class ModelProvider(ABC):
    def __init__(self, spec: ModelSpec)
    @classmethod @abstractmethod
    def runtime_available(cls) -> bool              # library/binary installed (cheap)
    @classmethod
    def model_available(cls, spec) -> bool          # default: spec.path is a file
    @abstractmethod
    def load(self) -> None                          # raise ModelLoadError
    @abstractmethod
    def unload(self) -> None                        # safe when not loaded
    @property @abstractmethod
    def is_loaded(self) -> bool
    @abstractmethod
    def generate(self, messages, params: GenerationParams) -> ProviderOutput   # raise GenerationTimeout / ModelError
```

`ModelSpec(name, path, tier, n_ctx, n_threads, n_batch, est_ram_mb, max_tokens,
temperature, top_p, repeat_penalty, timeout_s, extra)`: unknown keys from
`models.yaml` land in `extra`. `GenerationParams(max_tokens, temperature,
top_p, repeat_penalty, timeout_s, stop)`. `ProviderOutput(text, truncated,
completion_tokens)`. Errors: `ModelError` ⊃ `ModelUnavailable`,
`ModelLoadError`, `InsufficientMemory`, `GenerationTimeout`. See
[Custom model providers](model-providers.md).

## `generation.backend`

```python
@dataclass
class GenerationRequest: text: str; language: str | None; context: dict | None
@dataclass
class GenerationResult:  text: str; backend: str; handled: bool; metadata: dict
class GenerationBackend(ABC):
    def generate(self, request) -> GenerationResult   # handle, or decline with handled=False
```

The chain (scripted → local → cloud → offline) is assembled inside
`LanguageEngine`. Inserting your own backend currently means editing
`language/engine.py`; a configuration hook is planned. For a new local model
runtime, write a model provider instead: no core change needed.

## `core.settings`

`SETTINGS` (tuple of `Setting(key, env, section, description, default, kind,
choices, must_exist)`), `load(env=None, dotenv=..., yaml_path=...) -> Settings`,
`apply(settings)`, `Settings.get(key)`, `.sources[key]`, `.issues`, `.errors`,
`.public()` (secrets masked). See [Configuration](configuration.md).

## Planner (conversation entry point)

| Method | Purpose |
|---|---|
| `Planner(memory, verifiers=None, embodiment=None)` | Build the cognitive core |
| `respond(text) -> str` | Run one turn (thread-safe, one turn at a time) |
| `reset_conversation()` | Forget the current conversation; keep facts and identity |
| `set_user(name)` / `verify_identity(name, method, secret)` / `sign_out()` | Identity |
| `close()` | Stop plugins and unload models (idempotent) |
| `provider_info() -> dict` | Live status: backends, models, plugins, embodiment |

Everything else on `Planner` is internal.

## Bridge HTTP API

The bridge listens only on `127.0.0.1:8765`. Every API request needs
`Authorization: Bearer <token>`; the only exception is the built-in web
client's own static files at `/ui/`, whose API calls then carry the token. The token is minted at each launch, passed to
Godot, and written to `.aegis/bridge_token`. Browser origins must be listed in
`AEGIS_BRIDGE_ALLOWED_ORIGINS`.

| Method | Path | Returns / does |
|---|---|---|
| GET | `/state` | Reply, status, face pose, trust, user, language, health (polled by the UI) |
| GET | `/listen_status` | Microphone phase and input level |
| GET | `/memory`, `/trust`, `/emotion`, `/emotion/debug`, `/analytics` | Panels' data |
| GET | `/integrations`, `/tools`, `/plugins`, `/embodiment` | Backends, skills, plugins, body status |
| GET | `/version` | Aegis version, release name, API versions |
| GET | `/ui/` (and `/`) | The built-in web client (static files; no token for the page itself) |
| GET | `/settings`, `/identity`, `/audit`, `/conversation/history` | Settings, identity, audit tail, turns |
| POST | `/respond` `{text}` | Start a turn (async; poll `/state`) |
| POST | `/listen`, `/listen_cancel`, `/voice_respond` `{text}` | Voice input |
| POST | `/settings` `{user}` | Select a (claimed) profile |
| POST | `/identity/verify` `{user, method, secret}`, `/identity/sign_out` | Verification |
| POST | `/reset` | Reset the conversation |
| POST | `/shutdown` | Graceful shutdown (used by `aegis stop`) |

## Events

`EventBus.publish(topic, payload)` / `subscribe(topic or "*", callback)`.
Subscribers can't break the publisher.

| Topics | Payload | Contract |
|---|---|---|
| `emotion.detected`, `emotion.changed`, `emotion.state_changed`, `emotion.decayed`, `emotion.provider_fallback` | see `brain.emotion_engine.EMOTION_EVENTS` | enforced by tests |
| `plugin.started`, `plugin.failed`, `plugin.stopped`, `plugin.benched`, `plugin.skill_failed`, `plugin.<name>.<topic>` | `plugin`, plus `error` / `skill` / `error_kind` / `until` | informational |

Security events (identity, actions, permission denials) go to the audit log
(`logs/audit.jsonl`), not the bus.
