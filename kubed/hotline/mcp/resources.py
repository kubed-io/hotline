"""The resources: ``task://<task_id>``, and ``card://<namespace>/<name>`` while A2A is
served (MCP-19).

``card://`` is registered by ``A2AComponent``, not here: its interface URL would point
at a 404 with A2A off. The hotline skill is served too, as a plugin (``McpComponent``).
kubed-mcp's PLUG-72 reserves ``agent://`` for plugins, so Hotline serves no
``agent://`` of its own.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kubed.mcp import Inject
from kubed.mcp.protocol import INVALID_PARAMS, MCPError

from ..a2a.service import A2A
from ..caller import Caller
from ..domain import AgentOffline, TaskNotFound, UnknownAgent
from ..hub import Hub

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

TASK_URI = "task://{task_id}"
CARD_URI = "card://{namespace}/{name}"


async def card(
    namespace: str, name: str, a2a: Inject[A2A], caller: Inject[Caller]
) -> dict[str, Any]:
    """The agent's A2A Agent Card, as ``GET /agents/<namespace>/<name>/...`` serves
    it, scoped by the caller's ``Hotline-Agents`` (MCP-24). A read has no request base
    URL on every transport, so with ``a2a.public_url`` unset the interface URL is
    relative. An unknown or disabled agent is the directory's refusal, as
    ``INVALID_PARAMS`` with the URI."""
    base_url = (a2a.settings.public_url or "").rstrip("/")
    try:
        found = await a2a.card(
            caller.tenant, f"{namespace}/{name}", base_url=base_url, scope=caller.agents
        )
    except (UnknownAgent, AgentOffline) as refusal:
        uri = CARD_URI.format(namespace=namespace, name=name)
        raise MCPError(INVALID_PARAMS, str(refusal), data={"uri": uri}) from None
    return found.model_dump(mode="json", by_alias=True, exclude_none=True)


async def task(
    task_id: str, hub: Inject[Hub], caller: Inject[Caller]
) -> dict[str, Any]:
    """The caller's task record, without its backend state. Not found for anyone
    else, as FastMCP's own not-found is: ``INVALID_PARAMS``, with the URI."""
    try:
        record = await hub.get(caller.tenant, caller.agent, task_id)
    except TaskNotFound as missing:
        uri = TASK_URI.format(task_id=task_id)
        raise MCPError(INVALID_PARAMS, str(missing), data={"uri": uri}) from None
    return record.model_dump(mode="json", exclude={"backend_state"})


def register(mcp: QuickMCP) -> None:
    mcp.resource(TASK_URI, name="task", mime_type="application/json")(task)


def register_card(mcp: QuickMCP) -> None:
    """``card://``, which ``A2AComponent`` registers only while A2A is served."""
    mcp.resource(CARD_URI, name="card", mime_type="application/json")(card)
