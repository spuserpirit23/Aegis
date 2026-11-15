"""Public plugin and skill API (stable, API version 1.0). See docs/plugins.md.

PluginRegistry and PluginsConfig are public for testing plugins: their
stable surface is PluginsConfig(plugins={...}, offline=..., denied_capabilities=...),
PluginRegistry(config, env=..., embodiment=...), .discover(extra_dir=...),
.start_all(), .invoke(skill, arguments), .stop_all(), .status(), .records.
"""
from plugins.api import (API_VERSION, Health, Plugin, PluginConfigError, PluginContext, PluginError,
                         PluginManifest, SkillError, SkillSpec, fail, ok)
from plugins.registry import PluginRegistry, PluginsConfig, PluginState

__all__ = ["API_VERSION", "Health", "Plugin", "PluginConfigError", "PluginContext", "PluginError",
           "PluginManifest", "SkillError", "SkillSpec", "fail", "ok",
           "PluginRegistry", "PluginsConfig", "PluginState"]
