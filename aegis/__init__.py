"""Aegis framework: the public, versioned namespace.

Import extension APIs from here; everything outside `aegis.*` is internal
and may change between releases (see docs/versioning.md):

    from aegis.plugins import Plugin, PluginManifest, SkillSpec, ok   # plugins and skills
    from aegis.hardware import Sensor, Reading, load_embodiment       # bodies and devices
    from aegis.models import ModelProvider, ModelSpec, ProviderOutput # model runtimes
    from aegis.config import load, SETTINGS                           # settings

This module stays import-light (no submodules are imported here), so reading
the version never loads the cognitive core.
"""

__version__ = "0.5.0"
RELEASE_NAME = "Developer Preview"

# Each public surface is versioned on its own (MAJOR.MINOR). A plugin, device
# or provider targets one of these; see docs/versioning.md for the rules.
API_VERSIONS = {
    "plugins": "1.0",      # aegis.plugins   (plugins.api.API_VERSION)
    "hardware": "1.0",     # aegis.hardware  (hal.interfaces)
    "models": "1.0",       # aegis.models    (generation.models.provider)
    "config": "1.0",       # aegis.config    (core.settings)
    "bridge": "1",         # HTTP bridge paths (/v1 semantics)
}

__all__ = ["__version__", "RELEASE_NAME", "API_VERSIONS"]
