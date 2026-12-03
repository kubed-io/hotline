"""Adapters to remote agents. What a backend's author imports is here.

A backend's ``__init__`` may ask the container for these, by annotation; any other
parameter needs a default:

- ``httpx2.AsyncClient``: one client shared by every backend, closed with the server.
  Each exchange sets its own timeout.
- any config section class, such as ``kubed.hotline.config.HubSettings``.
"""

from __future__ import annotations

from .base import (
    STRICT,
    AgentAuth,
    AgentConfig,
    AuthType,
    Backend,
    BackendTask,
    EnvRef,
    HttpAgentConfig,
    Progress,
    TurnResult,
    UnknownInputError,
)
from .discovery import GROUP, BackendError, discover
from .registry import BackendRegistry, Line

__all__ = [
    "GROUP",
    "STRICT",
    "AgentAuth",
    "AgentConfig",
    "AuthType",
    "Backend",
    "BackendError",
    "BackendRegistry",
    "BackendTask",
    "EnvRef",
    "HttpAgentConfig",
    "Line",
    "Progress",
    "TurnResult",
    "UnknownInputError",
    "discover",
]
