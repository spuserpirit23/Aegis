# Skill development guide

A **skill** is one action Aegis can take: `spotify_pause`, `robot_move`,
`web_search`. It is described by a `SkillSpec` and lives inside a plugin (see
[Plugin development](plugins.md)). From one spec, Aegis derives:

- the tool declaration the cloud model sees (name, description, JSON Schema);
- the permission entry (minimum identity tier, confirmation);
- the yes/no question when confirmation is needed (`describe`);
- the routing words that send matching requests to a tool-capable model (`markers`).

## Anatomy

```python
SkillSpec(
    name="robot_move",                                   # permanent, snake_case
    description="Drive the robot forward or backward, at most 100 cm. It stops early "
                "if something is in the way.",           # written for the model
    parameters={"type": "object",
                "properties": {"direction": {"type": "string", "enum": ["forward", "backward"]},
                               "distance_cm": {"type": "number"}},
                "required": ["direction", "distance_cm"]},
    handler=self.move,                                   # called with the arguments as keywords
    min_status="claimed",                                # guest | claimed | verified
    requires_confirmation=True,                          # ask "yes?" first
    describe=lambda a: f"drive {a['direction']} {a['distance_cm']} cm",
    markers=("move forward", "go forward", "aage badho"),
    capabilities=frozenset({"actuator.motion"}),
    timeout_s=30,
)
```

## How a skill is called

1. The cloud model decides to call it with JSON arguments.
2. The Planner checks permission for the current speaker. If confirmation is
   required, the call becomes a pending action, and the next message decides
   it: "yes" runs it; anything else cancels it. It also expires after 120 s.
3. The registry validates the arguments against your schema: required keys,
   types, enums, no unexpected keys. A failure goes back to the model as an
   error and never reaches your code.
4. Your handler runs on a worker thread with `timeout_s`.
5. The result goes back to the model, which phrases the answer in the user's
   language.

Local models can't call skills. When a request matches a skill's `markers`
and a cloud key exists, the local model defers to the cloud. Without a key,
the local model answers honestly that it can't do that right now.

## Writing the description and schema

The description and schema are prompts. Make them precise:

- **Say what it does, its limits, and what the result means.** For example:
  "at most 100 cm"; "stops early if something is in the way".
- **Use `enum` for closed choices** and `required` for mandatory arguments.
  Optional arguments need defaults in the handler.
- **Supported types:** `string`, `integer`, `number`, `boolean`, `array`,
  `object`. Booleans are not accepted where a number is expected.
- **Keep argument names stable.** Adding an optional argument is compatible;
  changing a required one needs a new skill name.

## Results

Return a dict with `"ok"`, built with `ok(**facts)` or `fail(error)`:

```python
return ok(moved_cm=80.0, blocked=True, reason="stopped before chair", simulated=True)
```

- **Facts only.** The model turns them into words. Include whatever stops it
  from over-claiming: `simulated`, `blocked`, `requested` vs. actual values.
- **Keep results small.** They go back into the prompt.
- **For expected failures, raise `SkillError("a sentence for the user")`.** It
  isn't counted against the plugin's health.
- **Never return secrets, tokens or raw stack traces.**

## Choosing permissions

| Skill kind | `min_status` | `requires_confirmation` |
|---|---|---|
| Read public information (search, weather) | `guest` | no |
| Read the user's own data (calendar, now playing) | `claimed` | no |
| Change the user's things (play music, add an event) | `claimed` | when hard to undo |
| Outward-facing (send a message, post) | `claimed` or `verified` | **yes** |
| Physical motion | `claimed` | yes by default (setting) |
| Safety stops (robot stop) | `guest` | never |
| Locks, alarms, money | not offered by built-ins; if you add one: `verified` | **yes** |

Operators can tighten these in `plugins.yaml`; see
[Permissions](plugins.md#permissions).

## Markers (routing words)

`markers` are lowercase words or phrases. Single words match whole words;
phrases match as substrings. Include Hinglish and Devanagari forms your users
say (`"gaana bajao"`, `"गाना"`). Avoid bare common words like "stop" or
"light": every turn containing them would go to the cloud.

## Safety checklist

- [ ] Validate ranges inside the handler too (the schema can't express "at most 100")
- [ ] Bound everything: lengths (Discord's 2,000 characters), distances, counts
- [ ] Allow-lists for anything that touches the real world (`allowed_entities`)
- [ ] Disable mention pings and other amplification in outgoing messages
- [ ] A timeout on every network call; `SkillError` for unreachable services
- [ ] Results that say `simulated: true` whenever nothing physical happened

## Built-in skills for reference

| Skill | Plugin | Shows |
|---|---|---|
| `web_search` | `web_search` | guest skill, two providers, honest "no results" |
| `spotify_play`, `spotify_pause`, `spotify_now_playing` | `spotify` | OAuth refresh, token caching, device errors |
| `calendar_upcoming`, `calendar_add_event` | `calendar` | conditional skill (only when writable), confirmation |
| `discord_send` | `discord` | outward-facing: confirmation, no mentions, length cap |
| `home_state`, `home_turn_on`, `home_turn_off` | `smart_home` | allow-list, domain restriction |
| `robot_move`, `robot_turn`, `robot_stop`, `robot_status` | `robot` | hardware through the HAL, sensor readings, safety stop |
| `get_weather`, `remember_fact`, `forget_fact` | (built into the Planner) | `forget_fact`: the confirmation workflow |
