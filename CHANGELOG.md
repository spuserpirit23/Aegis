# Changelog

All notable changes to Aegis. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow the
rules in [docs/versioning.md](docs/versioning.md). Each entry lists **Added**,
**Changed**, **Deprecated**, **Removed**, **Fixed** and **Security** changes,
plus the **API versions** it ships.

## [Unreleased]

Nothing yet.

## [1.0.0] - 2026-11-16

The first release of Aegis as a framework: installable, configurable and
extensible without editing its core. Aegis is proprietary software
(see [LICENSE](LICENSE)); use requires a license from the copyright holder. Upgrading from the prototype:
[docs/migration.md](docs/migration.md).

API versions: plugins 1.0, hardware 1.0, models 1.0, config 1.0, bridge 1.

### Added
- **Proprietary license** (`LICENSE`): all rights reserved.
- **Public `aegis` namespace** (`aegis.plugins`, `aegis.hardware`, `aegis.models`,
  `aegis.config`) with per-surface API versions in `aegis.API_VERSIONS`.
- **Multi-SLM runtime** (`generation/models/`):
  - Qwen2.5 0.5B and 1.5B through llama.cpp (GGUF), behind one provider interface.
  - Deterministic task routing: simple tasks → 0.5B; complex and Hindi → 1.5B;
    tool requests defer to the cloud.
  - One resident model at a time: RAM-aware loading, idle unload, failure
    cooldown, background preload.
  - Reply checks for script and identity.
  - A selectable `runtime:` in `models.yaml` for custom providers.
- **Plugin system** (`plugins/`):
  - Discovery from `plugins/builtin/` and `AEGIS_PLUGINS_DIR`, and a lifecycle
    for each plugin.
  - Capability declarations and identity-tier permissions, with tighten-only
    overrides in config.
  - Failure isolation: a timeout per call, errors returned as results,
    repeat-failure benching.
  - Six example plugins: web search, Spotify, calendar, Discord, smart home, robot.
- **Hardware abstraction** (`hal/`):
  - Interfaces for speech in/out, motion, sensors, switches and expression.
  - A 2D simulation: the motion base, distance, bump and battery sensors agree.
  - Embodiment profiles: desktop, simulated rover, mobile, smart home.
  - Custom device types (`module:Factory` / `file.py:Factory`).
  - Each body's truthful `self_description` feeds the persona.
- **Configuration and tooling** (`core/`):
  - A central registry of all 21 settings; precedence environment > `.env` >
    `aegis.yaml` > default; validation; a generated `.env.example`.
  - The `aegis` command: `start`, `stop`, `status`, `doctor`, `config`, `logs`,
    `embodiments`, `plugins`, `models`, `release-check`, `--version`.
  - Rotating logs, plus a doctor report that masks secrets.
- **Installation**: `pyproject.toml` with optional extras (`language`, `voice`,
  `slm`, `emotion-local`, `robot`, `dev`, `desktop`), `install.sh` for
  Linux/macOS/Pi, a rewritten `install.bat`, and `aegis.bat` / `aegis.sh` wrappers.
- **Bridge**: `GET /version`, `GET /plugins`, `GET /embodiment`,
  `POST /shutdown` (graceful stop).
- **Built-in web client** at `/ui/` (`web_ui/index.html`): the AEGIS design
  (welcome screen, animated captions bar, plugin panels, instructions) as a
  live browser client for chat, voice, module data and settings. The page
  itself needs no token; its API calls use the bearer token from the
  `#token=` link the bridge prints. The bridge trusts its own origin, and
  `/` redirects to `/ui/`.
- **Documentation**: `docs/` (11 guides, including versioning, release and
  migration) and four tested example projects in `examples/`.
- **Language**: romanized Hindi (Hinglish) detection and replies
  (`language/hi_latn.yaml`), and a reply-language policy shared by all backends.
- `memory.json` now records a `schema_version` (see Changed).

### Changed
- **Start-up:**
  - `main.py` takes `--embodiment`, `--script` and `--list-embodiments`;
    `--cli` still works.
  - Settings are validated before start, and an invalid value stops it.
  - Shutdown always stops plugins, unloads models and halts motion.
- **Persona:** the identity text now comes from the running embodiment, not a
  fixed "no body yet".
- **`memory.json`:** written with `"schema_version": 1`. Older files are
  migrated on load. A file from a newer Aegis is used read-only and never
  overwritten.
- **Dependencies:** `pyproject.toml` is now the source of truth; the
  `requirements*.txt` files are kept in sync by a test.
- **The `./aegis` shell wrapper is now `./aegis.sh`**, freeing the name for the
  `aegis` package.

### Deprecated
- `brain.mind_loader.load_mind()`: it loaded `mind/*.md` files that no longer
  exist. Use `brain.mind.Mind().as_prompt()`. It will be removed in 1.1.0.

### Removed
- `providers/` (the old Gemini wrapper), superseded by the generation chain.
- `language/router.py` and `language/backend.py`, superseded by
  `language/engine.py` and `generation/`.

### Fixed
- **Routing:** Devanagari tool words (e.g. "मौसम") are now recognized; Python's
  `\w` split words at vowel signs.
- **Gitignore:** the `models/` rule also hid the `generation/models/` source package.
- **Local replies:**
  - Replies cut at the token limit end on a complete sentence.
  - The Hinglish prompt no longer gets copied word for word by small models.
- **Simulation:** a rover touching an obstacle could not drive away from it.
- **Benchmark script:** it crashed when printing Devanagari on Windows consoles.
- **Test suite:** it no longer loads a real Hugging Face model (it was slow and
  intermittently failing).

### Security
- **Plugins:**
  - Secrets come only from the environment, never from YAML.
  - Outward-facing and physical skills require confirmation by default.
  - Smart-home control uses an allow-list and can't operate locks or alarms.
  - Discord messages can't ping @everyone.
- **Bridge:** `POST /shutdown` requires the per-launch bearer token, like every
  other endpoint.

## Prototype history (unversioned)

Before 1.0.0, Aegis was developed without versions. Milestones from the git history:

- Identity and security: verified identities (PIN), claimed vs. guest tiers,
  protected profiles, the audit log, a bearer-token bridge.
- Emotion Engine v0.1: rule/local/cloud providers, events, typed context,
  configuration, guest trust handling.
- Language model integration (Gemini), the Godot UI with an animated face,
  multi-user memory, trust scoring.
