"""Who a request is from, and how it wants the surface shaped (MCP-1, MCP-2).

``Caller`` is built once per call from the request's headers and query, a header
beating a query parameter. A tool takes it as ``Inject[Caller]`` and a route builds
it from its own request, so no tool has an identity argument.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict
from starlette.requests import Request

from .domain import new_id

ANONYMOUS = "anonymous"
# The caller of an A2A request that names none (A2A-8).
A2A_ANONYMOUS = "a2a"

# (header, query parameter), headers lowercased as request_values() returns them.
AGENT = ("hotline-agent", "agent")
TASKS = ("hotline-tasks", "tasks")
TOOLS = ("hotline-tools", "tools")


class Caller(BaseModel):
    """One request's caller. Self-asserted: a deployment that keeps callers apart
    has its gateway set ``Hotline-Agent`` from a verified claim."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: str = ANONYMOUS
    tasks: Literal["auto", "off"] = "auto"
    tools: Literal["on", "off"] = "on"


def caller_of(request: Request | None = None, *, default: str = ANONYMOUS) -> Caller:
    """The caller of ``request``, or of the current MCP call when None.

    Off HTTP (stdio, the wiki generator) every value is its default.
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

    # TODO(kubed-io/hotline#6): MCP-1, an agent that isn't a slug, or a tasks or
    # tools value outside its two, is refused with the header named. MCP-16, a
    # worker reads the carried headers in place of the client's.
    return Caller(
        agent=read(AGENT) or default,
        tasks="off" if read(TASKS) == "off" else "auto",
        tools="off" if read(TOOLS) == "off" else "on",
    )


def carried(request: Request) -> Mapping[str, str | None]:
    """What kubed-mcp's carry snapshots for a tasked call's worker (MCP-16): the
    caller, and the task id the hub will use. Overwrites any value the client sent."""
    return {
        "hotline-carried-agent": caller_of(request).agent,
        "hotline-carried-task": new_id("tsk"),
    }
