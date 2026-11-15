# Plugin development guide

A **plugin** is a Python file that packages one or more **skills** (actions
the model can call) together with their configuration, secrets, lifecycle and
declared capabilities. Plugins never see the Planner, memory or identity; they
get a `PluginContext` and nothing else.

This guide builds a plugin step by step. The finished, tested version of a
similar one is [`examples/hello_plugin/dice.py`](../examples/hello_plugin/dice.py).

## 1. Create the file

Put it in `plugins/builtin/` (ships with Aegis) or, better for your own work,
any folder you name in `AEGIS_PLUGINS_DIR`. The registry imports every `*.py`
there that doesn't start with `_`, and uses the class named by
`PLUGIN_CLASS`.

```python
# my_plugins/weather_station.py
from aegis.plugins import Health, Plugin, PluginConfigError, PluginManifest, SkillError, SkillSpec, ok
import requests

class WeatherStationPlugin(Plugin):
    manifest = PluginManifest(
        name="weather_station",            # unique, snake_case
        version="1.0.0",                   # your plugin's version
        api_version="1.0",                 # the plugin API it targets
        description="Read my home weather station.",
        capabilities=frozenset({"network"}),
        config_defaults={"url": "http://192.168.1.50/data.json", "units": "C"},
        secrets=("WEATHER_STATION_KEY",),  # names only; values come from .env
    )

    def configure(self, ctx):
        super().configure(ctx)             # stores ctx as self.ctx
        self.url = ctx.setting("url")
        self.key = ctx.secret("WEATHER_STATION_KEY")   # raises PluginConfigError if unset
        if not self.url.startswith("http"):
            raise PluginConfigError("weather_station: settings.url must be http(s)")

    def skills(self):
        return [SkillSpec(
            name="station_reading",
            description="Current temperature and humidity from the user's home weather station.",
            parameters={"type": "object", "properties": {}},
            handler=self.reading,
            min_status="claimed",
            markers=("weather station", "outside temperature"),
            capabilities=frozenset({"network"}),
        )]

    def reading(self):
        try:
            r = requests.get(self.url, headers={"X-Key": self.key}, timeout=5)
        except requests.RequestException as exc:
            raise SkillError(f"the weather station isn't reachable ({type(exc).__name__})")
        data = r.json()
        return ok(temperature=data["t"], humidity=data["h"], units=self.ctx.setting("units"))

PLUGIN_CLASS = WeatherStationPlugin
```

## 2. Enable and configure it

In `plugins/plugins.yaml`, or in an embodiment profile's `plugins:` section:

```yaml
plugins:
  weather_station:
    enabled: true
    settings: {url: "http://192.168.1.50/data.json"}
```

In `.env`:

```
AEGIS_PLUGINS_DIR=my_plugins
WEATHER_STATION_KEY=...
```

`aegis plugins` lists what was discovered. `aegis doctor` warns when an
enabled plugin's secrets are missing. At runtime, `GET /plugins` and
`provider_info()["plugins"]` show each plugin's state.

## Lifecycle

```text
discovered ──(enabled in config)──► configure ──► skills() ──► start ──► running ──► stop ──► stopped
                                        │             │           │
                                        └─────────────┴───────────┴──► failed / rejected / disabled
```

| State | Meaning |
|---|---|
| `discovered` | Found, but not enabled |
| `running` | Its skills are offered to the model and registered with permissions |
| `disabled` | Enabled, but a capability it needs is denied, or the body lacks the hardware |
| `failed` | `configure`, `skills` or `start` raised; only this plugin is affected |
| `rejected` | Invalid: import error, bad manifest, incompatible `api_version`, a skill name clash, or undeclared capabilities |
| `stopped` | `stop()` ran at shutdown; its skills were unregistered |

Rules:

- `configure` validates settings and secrets. Do no network I/O there.
- `start` should return quickly.
- `stop` must not raise; errors are logged and swallowed anyway.
- `skills()` is called after `configure`, so skills can depend on settings.
  The built-in `smart_home` plugin, for example, sets `requires_confirmation`
  from `confirm_control`.

## Capabilities

Declare everything any skill may need in the manifest; each skill declares its
subset. Common capabilities:

| Capability | Meaning |
|---|---|
| `network` | Calls the network. Denied when `offline: true` |
| `media.control`, `messaging.send`, `calendar.read`, `calendar.write`, `home.control` | What the plugin acts on |
| `actuator.motion`, `actuator.switch`, `actuator.expression` | Embodiment hardware |
| `sensor.<kind>` | Embodiment sensors: `distance`, `battery`, `temperature`... |
| `voice.input`, `voice.output` | Embodiment speech devices |

How they're enforced:

- `denied_capabilities` in `plugins.yaml`, or `offline: true`, keeps plugins
  that need them off.
- Hardware capabilities (`actuator.*`, `sensor.*`, `voice.*`) must be present
  in the running embodiment, or the plugin stays off with a clear reason.
- Override `active_capabilities()` when a configuration needs less. The
  built-in calendar needs `network` only for a URL source, not a local file.
- `ctx.devices` contains only devices matching your declared capabilities,
  keyed `motion`, `expression`, `switch:<name>`, `sensor:<name>`. See
  [`examples/custom_hardware/plugins/desk_sensors.py`](../examples/custom_hardware/plugins/desk_sensors.py).

## Permissions

Each skill has a minimum identity tier:
- `guest`: anyone.
- `claimed`: said a name and confirmed it.
- `verified`: proved a credential.

`requires_confirmation=True` makes Aegis ask a yes/no question and run the
skill only if the speaker's next message is "yes", phrased with your
`describe` callback.

Operators can tighten a skill in config, but never loosen it:

```yaml
plugins:
  discord:
    enabled: true
    overrides:
      discord_send: {min_status: verified}
```

Permission is checked where the skill runs, every time, independent of trust.

## Failure isolation

- Each skill call runs on a worker thread with the skill's `timeout_s`.
- An exception, timeout or result without an `"ok"` key becomes
  `{"ok": false, "error": ...}` for the model. It's logged and published as
  `plugin.skill_failed`.
- After `max_failures` consecutive failures (default 3), the plugin is paused
  for `cooldown_s` (default 300 s) and publishes `plugin.benched`.
- Raise **`SkillError`** for expected problems ("no active device", "not in the
  allowed list"). The user hears the message, and it doesn't count towards
  pausing the plugin.
- Not contained: a crash inside native code takes Aegis down, because plugins
  run in-process. Keep native-heavy work in a separate process if that matters.

## Events and logging

`self.ctx.publish("reading_taken", {"value": 21.5})` publishes
`plugin.weather_station.reading_taken` on the event bus. Use `self.ctx.log`
for logging (it goes to `logs/aegis.log`). Never log secrets.

## Testing a plugin

Test without the network by injecting a fake session (see
`tests/test_plugins.py`). Build a registry and call skills the way Aegis does:

```python
from aegis.plugins import PluginRegistry, PluginsConfig
reg = PluginRegistry(PluginsConfig(plugins={"weather_station": {"enabled": True}}),
                     env={"WEATHER_STATION_KEY": "test"})
reg.discover(extra_dir="my_plugins")
assert reg.start_all() == ["weather_station"]
result = reg.invoke("station_reading", {})
```

## Checklist

- [ ] Manifest: unique name, `api_version="1.0"`, every capability declared, secrets by name only
- [ ] `configure` validates and fails clearly with `PluginConfigError`
- [ ] Each skill: a clear description, a JSON Schema, the lowest safe `min_status`, confirmation for anything outward-facing or destructive
- [ ] Expected failures raise `SkillError` with a sentence a user understands
- [ ] Results are `ok(...)` dicts holding only facts (simulated actions say so)
- [ ] Network calls have timeouts
- [ ] Tests with fakes; nothing real is called in tests
