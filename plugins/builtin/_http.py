"""Shared HTTP plumbing for the built-in plugins.

Network trouble (offline, DNS, refused, timeout) becomes a SkillError, an
expected failure that Aegis reports honestly without benching the plugin.
Anything else unexpected still raises and counts as a plugin failure.
"""
from __future__ import annotations

from typing import Any

import requests

from plugins.api import SkillError

DEFAULT_TIMEOUT_S = 8.0


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = "Aegis-assistant/1.0"
    return session


def request(session, method: str, url: str, *, service: str, **kwargs: Any):
    kwargs.setdefault("timeout", DEFAULT_TIMEOUT_S)
    try:
        return session.request(method, url, **kwargs)
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise SkillError(f"couldn't reach {service} ({type(exc).__name__}); "
                         f"check the internet connection") from exc


def json_or_error(response, service: str) -> Any:
    try:
        return response.json()
    except ValueError as exc:
        raise SkillError(f"{service} sent a reply that isn't JSON "
                         f"(HTTP {response.status_code})") from exc
