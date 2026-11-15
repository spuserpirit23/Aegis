"""Aegis plugins: optional skills behind one interface (see plugins/api.py).

Enable and configure them in plugins/plugins.yaml; secrets go in .env.
"""
from .api import (API_VERSION, Health, Plugin, PluginConfigError, PluginContext, PluginError,
                  PluginManifest, SkillError, SkillSpec, fail, ok)
from .registry import (PluginRegistry, PluginsConfig, PluginState, build_registry,
                       load_plugins_config, plugins_enabled)

__all__ = [
    "API_VERSION", "Health", "Plugin", "PluginConfigError", "PluginContext", "PluginError",
    "PluginManifest", "SkillError", "SkillSpec", "fail", "ok",
    "PluginRegistry", "PluginsConfig", "PluginState", "build_registry", "load_plugins_config",
    "plugins_enabled",
]
