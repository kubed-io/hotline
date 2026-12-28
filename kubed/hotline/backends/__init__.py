"""Adapters to remote agents. What a backend's author imports is here.

A backend's ``__init__`` may ask the container for these, by annotation; any other
parameter needs a default:

- ``httpx2.AsyncClient``: one client shared by every backend, closed with the server.
  Each exchange sets its own timeout.
- ``kubed.hotline.backends.outbound.StrangerClient``: the clients that reach an
  address Hotline didn't take from its config (BCK-37).
- any config section class, such as ``kubed.hotline.config.HubSettings``.
"""

from __future__ import annotations

from .base import (
    NO_CREDENTIAL,
    STRICT,
    AgentAuth,
    AgentEntry,
    AgentUrl,
    Answer,
    AuthType,
    Backend,
    BackendConfig,
    BackendTask,
    HttpBackendConfig,
    JobEvent,
    NoCredential,
    Progress,
    TurnResult,
    UnknownInputError,
)
from .discovery import BACKENDS, GROUP, BackendError, discover
from .registry import BackendRegistry, Line, resolve

__all__ = [
    "BACKENDS",
    "GROUP",
    "NO_CREDENTIAL",
    "STRICT",
    "AgentAuth",
    "AgentEntry",
    "AgentUrl",
    "Answer",
    "AuthType",
    "Backend",
    "BackendConfig",
    "BackendError",
    "BackendRegistry",
    "BackendTask",
    "HttpBackendConfig",
    "JobEvent",
    "Line",
    "NoCredential",
    "Progress",
    "TurnResult",
    "UnknownInputError",
    "discover",
    "resolve",
]
