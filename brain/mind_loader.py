"""Deprecated: the original Markdown persona loader.

The persona now lives in mind/*.yaml and is rendered by brain.mind.Mind.
This module loads mind/*.md files, which no longer exist, so it returns "".
Kept for one release so any external caller gets a warning instead of an
ImportError; removed in 0.6.0 (see CHANGELOG.md).
"""
from pathlib import Path

from core.deprecation import deprecated

_MIND_DIR = Path(__file__).parent.parent / "mind"
_LOAD_ORDER = ["identity.md", "personality.md", "communication.md"]


@deprecated(since="0.5.0", removal="0.6.0", alternative="brain.mind.Mind().as_prompt()")
def load_mind() -> str:
    sections = []
    for filename in _LOAD_ORDER:
        path = _MIND_DIR / filename
        if not path.exists():
            continue
        title = filename.removesuffix(".md").upper()
        sections.append(f"[{title}]\n{path.read_text().strip()}")

    if not sections:
        return ""

    return "\n\n".join(sections)
