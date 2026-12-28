"""One-per-page Flet service singletons.

Flet 1.2 auto-registers a Service when it is constructed, and unregisters it
after an event once nothing strongly references it. Components used to build
a fresh SharedPreferences/Clipboard/UrlLauncher on every call; caching the
instance on the page both keeps it registered and avoids duplicate native
service bindings.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def get_shared(page: Any, attr: str, factory: Callable[[], Any]) -> Any:
    """Return the page's cached service, constructing it on first use."""
    if page is None:
        return factory()
    current = getattr(page, attr, None)
    if current is None:
        current = factory()
        try:
            setattr(page, attr, current)
        except Exception:
            pass
    return current
