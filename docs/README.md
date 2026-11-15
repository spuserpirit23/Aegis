# Aegis developer documentation

Aegis is a framework for building an assistant with a persistent identity,
memory, trust, emotion and personality, which can run in different bodies (a
desktop, a simulated or real rover, a smart-home speaker) and on different
models (small local models, a cloud model, or scripted replies), in English,
Hindi and Hinglish.

You extend it without editing its core:

| To add... | You write... | Guide |
|---|---|---|
| A new ability (play music, search, move) | a **plugin** with one or more **skills** | [Plugins](plugins.md), [Skills](skills.md) |
| A new body or device | an **embodiment profile** (YAML), optionally a device class | [Hardware](hardware.md) |
| A different local model runtime | a **model provider** class | [Model providers](model-providers.md) |
| Different behaviour settings | `.env` / `aegis.yaml` entries | [Configuration](configuration.md) |

## What is stable, and what is not

Aegis 0.5.0 is the **Developer Preview**. Import extension APIs from the public
`aegis` namespace (`aegis.plugins`, `aegis.hardware`, `aegis.models`,
`aegis.config`); they are versioned and follow the
[stability and deprecation rules](versioning.md): additive changes only
within a major API version. Anything not listed, including
every attribute of the `Planner`, is internal and may change without notice.
Some parts of the designed Core API (typed turn requests, a state snapshot, a
shared error hierarchy) are **not implemented yet**; the reference marks them.

## Contents

1. [Architecture](architecture.md): the layers, what calls what, and one turn step by step
2. [Installation](installation.md): Windows, Linux, macOS, Raspberry Pi
3. [Configuration](configuration.md): every setting, where it can be set, validation
4. [Core API reference](core-api.md): the public interfaces and the bridge HTTP API
5. [Plugin development](plugins.md): package abilities; lifecycle, capabilities, permissions
6. [Skill development](skills.md): one action the model can call; schemas, results, safety
7. [Custom model providers](model-providers.md): run local models on another runtime
8. [Hardware integration](hardware.md): embodiments, devices, sensors, actuators, simulation
9. [Example projects](examples.md): four runnable examples, each covered by tests
10. [Troubleshooting](troubleshooting.md): symptoms, causes and fixes
11. [Versioning and compatibility](versioning.md): semver, what's public, deprecation, data compatibility
12. [Release workflow](releasing.md): how a release is checked, tagged and published
13. [Migration guides](migration.md): upgrading between versions (prototype → 0.5.0)

What changed in each release: [CHANGELOG.md](../CHANGELOG.md).

## Five-minute tour

```bash
./install.sh                      # Windows: install.bat
aegis doctor                      # what works on this machine, what's missing
aegis start -e rover --cli        # talk to a simulated rover in the terminal
aegis plugins                     # the plugins you could enable
```

On Windows run `aegis.bat` instead of `aegis` (or activate `.venv` first).
