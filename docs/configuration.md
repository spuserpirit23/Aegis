# Configuration

Every setting Aegis reads is declared once, in `core/settings.py`, with its
type, default and description. You can set each one in any of these places;
the first one that has a value wins:

1. **The process environment:** `AEGIS_EMBODIMENT=rover aegis start`
2. **`.env`** in the project root: secrets and per-machine values. Never commit it.
3. **`aegis.yaml`** in the project root: shared, non-secret project settings.
   Copy `aegis.example.yaml` to start. Secrets are refused here.
4. **The default** in the table below.

`aegis config` prints every setting's effective value and where it came from;
secrets are masked. `aegis start` refuses to run when a value is invalid, and
`aegis doctor` explains each problem.

## All settings

<!-- settings:start (generated from core/settings.py; a test keeps it in sync) -->
| Setting (`aegis.yaml`) | Environment variable | Default | Description |
|---|---|---|---|
| `gemini_api_key` (secret: `.env` only) | `GEMINI_API_KEY` | — | Gemini API key. Empty = no cloud model: local models and offline replies answer. |
| `cloud_model` | `AEGIS_MODEL` | `gemini-3.6-flash` | Cloud model id. |
| `embodiment` | `AEGIS_EMBODIMENT` | `desktop` | Embodiment profile: a name in embodiments/ or a .yaml path. |
| `local_models` | `AEGIS_LOCAL_MODELS` | `true` | Use local GGUF models (Qwen2.5 0.5B/1.5B via llama.cpp). |
| `models_dir` | `AEGIS_MODELS_DIR` | — | Folder holding the GGUF files (default: models/). |
| `models_config` | `AEGIS_MODELS_CONFIG` | — | Local model config (default: generation/models.yaml). |
| `fasttext_model` | `FASTTEXT_LID_MODEL` | `lid.176.ftz` | fasttext language-ID model file. |
| `stt_language` | `AEGIS_STT_LANGUAGE` | — | Force the speech-recognition locale, e.g. hi-IN (default: follow the conversation). |
| `emotion_provider` | `AEGIS_EMOTION_PROVIDER` | — | Emotion analysis: rule (no model), local (transformers), cloud (Gemini), auto. One of: rule, local, cloud, auto. |
| `emotion_config` | `AEGIS_EMOTION_CONFIG` | — | Emotion engine config (default: mind/emotion.yaml). |
| `emotion_cloud_model` | `AEGIS_EMOTION_CLOUD_MODEL` | — | Cloud model for emotion analysis. |
| `emotion_local_model` | `AEGIS_EMOTION_LOCAL_MODEL` | — | Hugging Face model for local emotion analysis. |
| `plugins` | `AEGIS_PLUGINS` | `true` | Enable the plugin system. |
| `plugins_config` | `AEGIS_PLUGINS_CONFIG` | — | Plugin config (default: plugins/plugins.yaml). |
| `plugins_dir` | `AEGIS_PLUGINS_DIR` | — | Extra folder of your own plugins (*.py defining PLUGIN_CLASS). |
| `memory_path` | `AEGIS_MEMORY_PATH` | `memory.json` | Conversation memory file (relative to the project root). |
| `bridge_token` (secret: `.env` only) | `AEGIS_BRIDGE_TOKEN` | — | Fixed bridge token. Leave empty: a fresh one is minted every launch. |
| `bridge_allowed_origins` | `AEGIS_BRIDGE_ALLOWED_ORIGINS` | — | Browser origins allowed to call the bridge, comma-separated. |
| `audit_log` | `AEGIS_AUDIT_LOG` | — | Security audit log (default: logs/audit.jsonl). |
| `log_level` | `AEGIS_LOG_LEVEL` | `INFO` | Log file level. One of: DEBUG, INFO, WARNING, ERROR. |
| `log_file` | `AEGIS_LOG_FILE` | `logs/aegis.log` | Application log (default: logs/aegis.log; 'off' disables it). |
<!-- settings:end -->

Boolean settings accept `1/0`, `true/false`, `yes/no` and `on/off`. Relative
paths are resolved against the project root.

## Module configuration files

Settings above choose *which* files are used; these files hold each module's
own options. They are validated when loaded, and `aegis doctor` reports problems.

| File | Configures | Override with |
|---|---|---|
| `generation/models.yaml` | Local models: `runtime`, per-model files/tiers/limits, RAM reserve, idle unload, routing markers | `AEGIS_MODELS_CONFIG` |
| `mind/emotion.yaml` | Emotion provider, decay half-lives, regulation | `AEGIS_EMOTION_CONFIG` |
| `mind/identity.yaml`, `personality.yaml`, `communication.yaml`, `values.yaml` | Persona text and trust-dependent tone | (edit in place) |
| `language/config.yaml`, `en.yaml`, `hi.yaml`, `hi_latn.yaml` | Supported languages, scripted intents and their replies | (edit in place) |
| `plugins/plugins.yaml` | Which plugins are enabled, their settings, tighten-only permission overrides | `AEGIS_PLUGINS_CONFIG` |
| `embodiments/*.yaml` | Bodies: voice devices, actuators, sensors, UI, self-description, plugin overrides | `AEGIS_EMBODIMENT` |

### Model configuration (`generation/models.yaml`)

```yaml
runtime: llama_cpp            # or "package.module:Class" / "file.py:Class" (see model-providers.md)
reserve_mb: 600               # free RAM that must remain after a model loads
idle_unload_s: 600            # unload the resident model after this long idle (0 = never)
preload: qwen2.5-0.5b         # warm this model at startup ("" = on first use)
models:
  qwen2.5-0.5b: {file: qwen2.5-0.5b-instruct-q4_k_m.gguf, tier: 1, n_ctx: 2048,
                 est_ram_mb: 700, max_tokens: 90, temperature: 0.7, timeout_s: 30}
routing:
  small: qwen2.5-0.5b         # simple tasks
  large: qwen2.5-1.5b         # complex and Hindi tasks
  downgrade: {complex: true, hindi: false}
```

`est_ram_mb` values are planning estimates. Replace them with numbers from
`aegis models bench` on your target machine.

### Hardware configuration (`embodiments/<name>.yaml`)

See [Hardware integration](hardware.md) for every slot and device type.

### Plugin configuration (`plugins/plugins.yaml`)

```yaml
offline: false                # true = deny the "network" capability to every plugin
denied_capabilities: []       # e.g. [actuator.motion, messaging.send]
max_failures: 3               # consecutive failures before a plugin is paused
cooldown_s: 300
plugins:
  web_search:
    enabled: true
    settings: {provider: searxng, searxng_url: "http://localhost:8888"}
    overrides:
      web_search: {min_status: claimed}     # may only tighten
```

Plugin secrets (for example `SPOTIFY_REFRESH_TOKEN`) go in `.env`;
`.env.example` lists every built-in plugin's secrets.

## Keeping the examples in sync

After adding a setting to `core/settings.py`, regenerate the generated files:

```bash
aegis env-example --write            # .env.example
aegis env-example --write --yaml     # aegis.example.yaml
```

Then update the table above from `core.settings.markdown_table()`. Tests fail
until all three match the registry, and also fail if code reads an `AEGIS_*`
variable that isn't registered.
