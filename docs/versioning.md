# Versioning, API stability and compatibility

Aegis has **one package version** for releases, and **separate API versions**
for each public surface that extensions build on. A plugin written for plugin
API 1.0 keeps working across package releases for as long as the plugin API
stays at 1.x, even if other parts of Aegis change a lot.

## Package version (semantic versioning)

The version lives in one place, `aegis/__init__.py` (`__version__`), and is
read by `pyproject.toml`, `aegis --version`, `aegis doctor`, `GET /version` and
the release check. It follows [Semantic Versioning](https://semver.org) in
PEP 440 spelling:

| Change | Before 1.0 (now) | From 1.0 |
|---|---|---|
| Breaking change to a **stable** API | Minor bump (0.5 → 0.6), after one release of deprecation | Major bump (1.x → 2.0) |
| New feature, compatible | Minor bump | Minor bump |
| Bug fix only | Patch bump (0.5.0 → 0.5.1) | Patch bump |
| Pre-release | `0.6.0a1`, `0.6.0b1`, `0.6.0rc1` | same |

Before 1.0, minor versions may contain breaking changes, but only after the
deprecation period below, and never to an API that keeps its major API version.

## What is public

Only these are public, and only these are covered by the stability rules:

| Surface | Import from | API version |
|---|---|---|
| Plugins and skills | `aegis.plugins` | `aegis.API_VERSIONS["plugins"]` = 1.0 |
| Hardware and embodiments | `aegis.hardware` | 1.0 |
| Model providers | `aegis.models` | 1.0 |
| Settings | `aegis.config`, the setting names and environment variables | 1.0 |
| Bridge HTTP API | paths and JSON fields in [core-api.md](core-api.md#bridge-http-api) | 1 |
| Event topics | the `emotion.*` and `plugin.*` topics in [core-api.md](core-api.md#events) | per topic |
| Files and formats | `embodiments/*.yaml` and `plugins.yaml` keys, `memory.json` | see below |
| Commands | `aegis` subcommands and their documented flags | follows the package version |

Everything else is **internal**: modules imported directly (`brain.*`,
`generation.*` other than through `aegis.models`, `hal.simulation`...),
`Planner` attributes, private names (`_x`), log message wording, and the
exact text of replies. Internal code can change in any release.

The internal modules `plugins.api`, `hal.interfaces` and
`generation.models.provider` currently work as well, since `aegis.*`
re-exports them. Prefer `aegis.*`: the internals may move.

## API stability rules

Within one major API version (for example plugin API 1.x):

1. **Add, never remove.** New classes, functions, optional parameters,
   optional dataclass fields with defaults, new capabilities and new
   settings are fine.
2. **No changed meaning.** A name keeps its type and behaviour. A field keeps
   its unit. A default changes only if the old behaviour stays reachable.
3. **Tolerant readers.** Aegis ignores unknown keys in profiles,
   `plugins.yaml` entries, event payloads and JSON, and so must your code.
4. **Errors stay in their family.** A new failure is raised as an existing
   documented exception type (or a new subclass of one).
5. **The minor API version goes up** (1.0 → 1.1) when something is added.
   Extensions declare the version they need (`api_version="1.0"`). Aegis loads
   an extension when the majors match and the extension's minor version isn't
   newer than its own; otherwise it rejects it with a clear message.

A breaking change means a new major API version (2.0), announced in the
changelog with a migration guide. Where practical, the old version stays
supported alongside the new one for at least one package release.

## Deprecation policy

Nothing public disappears without warning:

1. **Deprecate.** The changelog lists it under **Deprecated**, with the
   replacement and the release that will remove it. The code keeps working
   and emits a `DeprecationWarning`, logged once, through
   `core.deprecation.deprecated(since=..., removal=..., alternative=...)`.
2. **Wait.** It stays at least one minor release. Before 1.0 that's at least
   the next minor (deprecated in 0.5 → removed in 0.6 at the earliest).
3. **Remove.** The changelog lists it under **Removed**, with a migration note.

Run your tests with `python -W error::DeprecationWarning -m pytest` to find
uses early.

Currently deprecated: `brain.mind_loader.load_mind()` (since 0.5.0, removal
0.6.0, use `brain.mind.Mind().as_prompt()`).

## Backward compatibility of data and configuration

| What | Policy |
|---|---|
| `memory.json` | Carries `schema_version` (currently 1). Newer Aegis versions migrate older files automatically when loading them. A file written by a **newer** Aegis is read but never overwritten, so downgrading can't lose data. Back the file up before a major upgrade anyway. |
| Settings and environment variables | Names are permanent within a major version. A renamed setting keeps its old name working, with a warning, for one minor release. |
| `embodiments/*.yaml`, `plugins.yaml`, `models.yaml` | Keys are added, not renamed. Unknown keys are ignored. A removed key is first deprecated (warned about at load). |
| Skill names | Permanent for their plugin. Breaking changes use a new name (`spotify_play_v2`). |
| Bridge | Fields are only added. A breaking change would introduce `/v2/` paths alongside v1. |
| Audit log (`logs/audit.jsonl`) | One JSON object per line. Fields are added, not renamed. |

## What "Developer Preview" means

0.5.0 is the first release meant for other developers. The APIs above are
stable, under the rules on this page. Two other expectations:

- **The internals will still move:** for example, the Planner's Gemini tool
  loop moves out of the Planner, and internal packages move under `aegis/`.
- **Support is limited:** it's tested on Windows with Python 3.11; Linux,
  macOS and the Raspberry Pi installers exist but have had less testing. See
  the changelog's known limits.
