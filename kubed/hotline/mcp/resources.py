"""The resources: ``task://<task_id>`` (MCP-19).

The hotline skill is served too, as a plugin (``McpComponent``). kubed-mcp's PLUG-72
reserves ``agent://`` for plugins, so Hotline serves no ``agent://`` of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kubed.mcp import Inject
from kubed.mcp.protocol import INVALID_PARAMS, MCPError

from ..caller import Caller
from ..domain import TaskNotFound
from ..hub import Hub

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

TASK_URI = "task://{task_id}"


async def agent(name: str, hub: Inject[Hub]) -> dict[str, Any]:
    """The agent's A2A Agent Card (A2A-5). Not registered: kubed-mcp's PLUG-72
    reserves ``agent://`` for plugins, and the hotline skill is one, so #7 serves the
    card under another scheme."""
    raise NotImplementedError("MCP-19, A2A-5: kubed-io/hotline#7")


async def task(
    task_id: str, hub: Inject[Hub], caller: Inject[Caller]
) -> dict[str, Any]:
    """The caller's task record, without its backend state. Not found for anyone
    else, as FastMCP's own not-found is: ``INVALID_PARAMS``, with the URI."""
    try:
        record = await hub.get(caller.agent, task_id)
    except TaskNotFound as missing:
        uri = TASK_URI.format(task_id=task_id)
        raise MCPError(INVALID_PARAMS, str(missing), data={"uri": uri}) from None
    return record.model_dump(mode="json", exclude={"backend_state"})


def register(mcp: QuickMCP) -> None:
    mcp.resource(TASK_URI, name="task", mime_type="application/json")(task)
