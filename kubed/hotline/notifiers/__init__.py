"""Notifiers: what tells an outside system that mail waits (MAIL-38). What a
notifier's author imports is here.

A notifier's ``__init__`` may ask the container for these, by annotation; any other
parameter needs a default:

- ``httpx2.AsyncClient``: the client every backend shares, closed with the server.
- any config section class, such as ``kubed.hotline.config.HubSettings``.
"""

from __future__ import annotations

from .base import Notifier, NotifierConfig, NotifyFailed
from .discovery import GROUP, NOTIFIERS, NotifierError, discover_notifiers
from .registry import NotifierRegistry

__all__ = [
    "GROUP",
    "NOTIFIERS",
    "Notifier",
    "NotifierConfig",
    "NotifierError",
    "NotifierRegistry",
    "NotifyFailed",
    "discover_notifiers",
]
