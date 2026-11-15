# Architecture

Aegis is a cognitive core (identity, memory, trust, emotion, personality,
language and reply generation) surrounded by replaceable edges: user
interfaces, bodies (embodiments), plugins and model runtimes. The core never
imports hardware, a specific plugin or a specific local model runtime.

```text
 people ─► UI (hal/ui.py: terminal, headless script, HTTP bridge + Godot face)
            │  respond(text) / reset_conversation()
            ▼
 ┌──────────────────────────── cognitive core ────────────────────────────┐
 │ Planner (brain/planner.py): one turn at a time                         │
 │   identity ─ memory ─ trust ─ permission ─ emotion engine ─ mind       │
 │   (brain/identity, memory, trust, permission, emotion_*, mind.py)      │
 │        │                                                               │
 │        ▼                                                               │
 │ LanguageEngine (language/): detect en/hi/Hinglish, intent, reply style │
 │        │                                                               │
 │        ▼                                                               │
 │ GenerationRouter (generation/): first backend that answers wins        │
 │   scripted ─► local SLMs ─► cloud model ─► offline                     │
 └────────┼───────────────────────┼──────────────────────┼────────────────┘
          │                       │                      │
   ModelManager + provider   Gemini tool loop      PluginRegistry
   (generation/models/)      (in the Planner)      (plugins/) ─ skills
                                                         │
                                         devices limited to declared capabilities
                                                         │
                                   Embodiment (hal/): voice in/out, motion,
                                   sensors, switches, expression; real or simulated
```

## Packages

| Package | Responsibility |
|---|---|
| `brain/` | Planner (turn orchestration), identity and verification, multi-user memory, trust scoring, permissions, confirmation workflow, emotion engine, persona (Mind) |
| `language/` | Language detection, scripted intents, reply-language policy, the generation chain wiring |
| `generation/` | The generation contract and backends; `generation/models/` is the local multi-SLM runtime (provider interface, task router, RAM-aware manager) |
| `plugins/` | Plugin API, registry (discovery, lifecycle, capabilities, permissions, isolation) and the built-in example plugins |
| `hal/` | Hardware abstraction: device interfaces, simulation, real adapters, embodiment profiles, user interfaces |
| `core/` | Central settings, logging, diagnostics (`aegis doctor`), run state and the `aegis` command |
| `voice/` | Desktop speech: microphone + Google web speech, pyttsx3 output (wrapped by `hal.devices`) |
| `skills/` | The built-in weather skill (predates plugins; not yet a plugin) |
| `aegis_bridge.py` | Loopback HTTP API for UIs, with a per-launch bearer token |
| `godot_ui/` | The Godot desktop UI and animated face |

## Startup

`aegis start` (or `python main.py`):

1. `core.settings.load()` reads the environment, `.env` and `aegis.yaml`, and
   validates them. Errors stop the start with a message.
2. Logging starts (`logs/aegis.log`); the PID is written to `.aegis/aegis.pid`.
3. The embodiment profile is loaded and its devices started. A device that
   fails to start is dropped and reported, never fatal.
4. The `Planner` is built with the embodiment:
   - the emotion engine from `mind/emotion.yaml`;
   - the plugin registry: plugins from `plugins/plugins.yaml` plus the
     profile's overrides, gated by the body's capabilities;
   - the local model manager from `generation/models.yaml`, with a background
     preload;
   - the language engine and generation chain.
5. The profile's UI runs until exit, Ctrl+C, SIGTERM or `aegis stop`.
6. Shutdown, always in this order: plugins stopped, models unloaded, motion
   halted, devices stopped, PID file removed.

## One turn

1. **Pending decisions first.** A yes/no to a pending action (for example
   "forget my project") or to a proposed name is resolved before anything else.
2. **Speaker.** Name introductions are proposed and need a "yes"; protected
   profiles need verification (`brain/identity.py`).
3. **Memory and emotion.** The user turn is stored, explicit facts are saved,
   and the emotion engine updates its perception of the user and Aegis's own
   regulated state.
4. **Language.** The language engine detects the language and Hindi script,
   matches scripted intents, and attaches the reply-language instruction.
5. **Generation.** The router tries each backend in turn:
   - **Scripted:** greetings, status, thanks and farewell, when allowed.
   - **Local model:** never answers identity or action outcomes. It picks a
     model by task: simple → 0.5B; complex or Hindi → 1.5B; tool requests →
     the cloud, when available. Replies in the wrong script or with a foreign
     identity are rejected.
   - **Cloud model:** Gemini with tools. Each tool call is permission-checked;
     risky skills become a pending action awaiting "yes".
   - **Offline:** a deterministic scripted answer in the user's language. It
     always answers.
6. **Reply.** The reply is stored, then spoken through the body's speech
   output and shown in the UI.

## Design rules the code follows

- **Trust is not permission.** Trust shapes tone. Permission decides actions
  by identity tier, checked where each skill runs.
- **Honest embodiment.** Each profile's `self_description` feeds the persona,
  and every simulated device marks its results `simulated`.
- **Degrade, don't crash.** Missing models, keys, devices or plugins remove
  only that feature, and say why (`aegis doctor`, `/integrations`).
- **One resident local model.** The manager swaps models only when the task
  needs a bigger one, and checks free RAM first.

## Known structural debts

Recorded in the Architecture Report and not yet fixed:
- The `Planner` still owns the Gemini client and its tool loop.
- Cloud and local models keep separate conversation histories.
- The bridge reads Planner attributes directly.
- Only the cloud model can call tools, so offline the rover can talk but not move.
