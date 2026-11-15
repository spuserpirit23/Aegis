"""Public settings API (stable, API version 1.0). See docs/configuration.md."""
from core.settings import SETTINGS, Issue, Setting, Settings, apply, load

__all__ = ["SETTINGS", "Issue", "Setting", "Settings", "apply", "load"]
