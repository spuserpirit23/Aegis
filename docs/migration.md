# Migration guides

One section per release that requires action. Read the sections between
your current version and the new one, oldest first.

## Prototype → 0.5.0 (Developer Preview)

This applies if you ran Aegis from the repository before 0.5.0: the version
with `run.bat`, `requirements.txt` and `providers/gemini.py`. Your data and
`.env` carry over; a few commands and code paths changed.

### Steps

1. **Back up** `memory.json` and `.env`.
2. **Reinstall:**
   - Windows: `install.bat` (add `--slm` for local models).
   - Linux, macOS, Pi: `./install.sh`.

   This replaces the old `pip install -r requirements.txt` with an editable
   install from `pyproject.toml`, and creates `.env` from `.env.example` only
   if you don't already have one.
3. **Run `aegis doctor`** and fix anything it reports.
4. **Optional:** run `aegis models fetch` to use local models offline.

### What happens to your data

- **`memory.json`** is upgraded in place the first time 0.5.0 loads it:
  `"schema_version": 1` is added, and nothing else changes. Profiles, facts,
  identities and PIN credentials are kept.
- If you go back to the prototype afterwards, it ignores the new field.
- `.env` works unchanged. Every variable it can hold is now listed in
  `.env.example`.

### Commands

| Before | Now |
|---|---|
| `run.bat` / `python main.py --cli` | unchanged, or `aegis start --cli` |
| `run_ui.bat` / `python main.py` | unchanged, or `aegis start` |
| `./aegis ...` (shell wrapper, briefly in development builds) | `./aegis.sh ...` |
| `pip install -r requirements.txt` | `pip install -e ".[desktop]"` (the installers do this) |
| `install.bat --local` | unchanged, or `install.bat --slm` for local models |
| (none) | `aegis stop`, `aegis status`, `aegis doctor`, `aegis config`, `aegis logs` |

### Code that imported Aegis internals

Prefer the public namespace from now on: `aegis.plugins`, `aegis.hardware`,
`aegis.models` and `aegis.config` (see [versioning](versioning.md#what-is-public)).

| Before | Now |
|---|---|
| `providers.gemini` | Removed. The cloud model is wired in `brain/planner.py` and wrapped by `generation.CloudLLMBackend` |
| `language.router`, `language.backend` | Removed. Use `language.engine.LanguageEngine` and the `generation` package |
| `generation.local.LocalModelBackend(provider)` | Now `LocalModelBackend(manager, selector, ...)`. Write a model provider instead ([guide](model-providers.md)) |
| `main.build_planner()` | `main.build_planner(embodiment=None, memory_path="memory.json")` |
| `aegis_bridge.TOOLS` for the tool list | `planner.tools` (built-in tools plus plugin skills) |
| `main._find_godot()` | `hal.ui.find_godot()`. The old name still works for now |
| `brain.mind_loader.load_mind()` | Deprecated: use `brain.mind.Mind().as_prompt()`. Removed in 0.6.0 |
| `Mind.as_prompt(trust, emotion)` | Unchanged; an optional `embodiment=` text was added |
| Adding a skill in `skills/` + `planner.TOOLS` + `permission.py` | Write a plugin with a `SkillSpec` ([guide](plugins.md)); nothing in the core changes |

### Behaviour you might notice

- **Persona:** Aegis's self-description now comes from the embodiment. The
  default desktop says it has no body. The `rover` profile says it's a
  simulated rover.
- **Bad config stops the start:** an invalid setting now stops `aegis start`
  with a message, instead of being silently ignored.
- **Logs:** written to `logs/aegis.log` (rotating).
- **Local models:** when installed, simple English turns may be answered
  locally instead of by the cloud model. `AEGIS_LOCAL_MODELS=0` restores
  cloud-first behaviour.
