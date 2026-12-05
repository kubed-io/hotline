"""Who a request is from, and how it wants the surface shaped (MCP-1, MCP-2).

``Caller`` is built once per call from the request's headers and query, a header
beating a query parameter. A tool takes it as ``Inject[Caller]`` and a route builds
it from its own request, so no tool has an identity argument.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict
from starlette.requests import Request

from .backends.base import SLUG
from .domain import InvalidRequest, new_id

ANONYMOUS = "anonymous"
# The caller of an A2A request that names none (A2A-8).
A2A_ANONYMOUS = "a2a"

# (header, query parameter), headers lowercased as request_values() returns them.
AGENT = ("hotline-agent", "agent")
TASKS = ("hotline-tasks", "tasks")
TOOLS = ("hotline-tools", "tools")
# What kubed-mcp's carry writes for a tasked call's worker (MCP-16).
CARRIED_AGENT = "hotline-carried-agent"
CARRIED_TASK = "hotline-carried-task"


class Caller(BaseModel):
    """One request's caller. Self-asserted: a deployment that keeps callers apart
    has its gateway set ``Hotline-Agent`` from a verified claim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: str = ANONYMOUS
    tasks: Literal["auto", "off"] = "auto"
    tools: Literal["directory", "agents", "off"] = "directory"


def on_worker() -> bool:
    """True only in a tasked call's worker, never in a request handler."""
    from kubed.mcp.container import WORKER

    return WORKER.get() is not None


def caller_of(request: Request | None = None, *, default: str = ANONYMOUS) -> Caller:
    """The caller of ``request``, or of the current MCP call when None.

    A header beats a query parameter. A bad value is refused with the header named,
    never quoted. On a worker the agent is the one the carry snapshotted; on a live
    request ``hotline-carried-*`` is ignored. Off HTTP every value is its default.
    """
    from kubed.mcp.request import request_values

    values = request_values(request)
    if values is None:
        return Caller(agent=default)
    query, headers = values

    def read(names: tuple[str, str]) -> str | None:
        header, param = names
        found = headers.get(header) or query.get(param)
        return found[0].strip() or None if found else None

    agent = read(AGENT)
    if request is None and on_worker():
        carried_agent = headers.get(CARRIED_AGENT)
        if carried_agent:
            agent = carried_agent[0].strip() or None
    if agent is not None and not re.fullmatch(SLUG, agent):
        raise InvalidRequest(
            "Hotline-Agent must be a slug: lowercase letters, digits and hyphens, "
            "at most 64 characters."
        )
    tasks = read(TASKS) or "auto"
    if tasks not in ("auto", "off"):
        raise InvalidRequest("Hotline-Tasks must be auto or off.")
    tools = read(TOOLS) or "directory"
    if tools not in ("directory", "agents", "off"):
        raise InvalidRequest("Hotline-Tools must be directory, agents or off.")
    return Caller(agent=agent or default, tasks=tasks, tools=tools)  # type: ignore[arg-type]


def carried(request: Request) -> Mapping[str, str | None]:
    """What kubed-mcp's carry snapshots for a tasked call's worker (MCP-16): the
    caller, and the task id the hub will use. Overwrites any value the client sent."""
    return {
        CARRIED_AGENT: caller_of(request).agent,
        CARRIED_TASK: new_id("tsk"),
    }


def carried_task() -> str | None:
    """The task id the carry minted, on a worker; None on a live request or stdio."""
    from kubed.mcp.request import request_values

    if not on_worker():
        return None
    values = request_values()
    if values is None:
        return None
    found = values[1].get(CARRIED_TASK)
    return found[0] if found else None
