"""Deprecation warnings, per docs/versioning.md.

A public name is never removed without warning: it first keeps working for
at least one minor release while emitting a DeprecationWarning that says
when it will go and what to use instead. Each name warns once per process,
and the warning is also logged so it shows up in logs/aegis.log.
"""
from __future__ import annotations

import functools
import logging
import warnings
from typing import Callable

log = logging.getLogger("aegis.deprecation")
_warned: set[str] = set()


def warn_deprecated(name: str, *, since: str, removal: str, alternative: str | None = None,
                    stacklevel: int = 3) -> None:
    message = f"{name} is deprecated since Aegis {since} and will be removed in {removal}."
    if alternative:
        message += f" Use {alternative} instead."
    if name not in _warned:
        _warned.add(name)
        log.warning(message)
    warnings.warn(message, DeprecationWarning, stacklevel=stacklevel)


def deprecated(*, since: str, removal: str, alternative: str | None = None) -> Callable:
    """Decorator for a deprecated function or method."""
    def wrap(fn: Callable) -> Callable:
        name = f"{fn.__module__}.{fn.__qualname__}"

        @functools.wraps(fn)
        def inner(*args, **kwargs):
            warn_deprecated(name, since=since, removal=removal, alternative=alternative)
            return fn(*args, **kwargs)

        inner.__deprecated__ = {"since": since, "removal": removal, "alternative": alternative}
        return inner
    return wrap
