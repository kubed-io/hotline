"""The resources: ``agent://<name>`` and ``task://<task_id>`` (MCP-19)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kubed.mcp import Inject

from ..caller import Caller
from ..hub import Hub

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

_ISSUE = "kubed-io/hotline#6"

AGENT_URI = "agent://{name}"
TASK_URI = "task://{task_id}"


async def agent(name: str, hub: Inject[Hub]) -> dict[str, Any]:
    """The agent's A2A Agent Card (A2A-5)."""
    raise NotImplementedError(f"MCP-19: {_ISSUE}")


async def task(
    task_id: str, hub: Inject[Hub], caller: Inject[Caller]
) -> dict[str, Any]:
    """The caller's task record, without its backend state. Not found for anyone
    else."""
    raise NotImplementedError(f"MCP-19: {_ISSUE}")


def register(mcp: QuickMCP) -> None:
    mcp.resource(AGENT_URI, name="agent", mime_type="application/json")(agent)
    mcp.resource(TASK_URI, name="task", mime_type="application/json")(task)
