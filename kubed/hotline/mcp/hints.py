"""What a ``send_message`` result says to read next (MCP-33), and Hotline's own writes
of the gateway prefix (GW-11).

A result is the ``TaskView`` JSON, then a link per thing to read: the task while it
still works, and ``a2a://inbox/_next`` with how many messages wait, for a proven
member. Each link is kubed-mcp's ``resource_link``: a ``ResourceLink`` and its line
of text, both in the request's prefix (RES-11). A hint never fails the send.

kubed-mcp writes no path A result and no path A ``ToolError`` (0.13 writes a direct
call's, GW-17), so an address Hotline puts in its own text goes through ``written``.
kubed-mcp's write is idempotent, so path B's second write leaves it as it is.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import anyio
from kubed.mcp import ToolResult, gateway
from kubed.mcp.protocol import types
from kubed.mcp.resources import resource_link

from ..domain import TaskState
from ..views import TaskView

if TYPE_CHECKING:
    from ..caller import Caller
    from ..hub import Hub

log = logging.getLogger(__name__)

JSON = "application/json"
AUDIENCE = {"audience": ["assistant"]}
TASK_HINT = (
    "still working; read it with ?wait=30 for its next change, and never resend."
)
INBOX_HINT = "{count} more in your inbox; read it until its message is null."
NEXT = "a2a://inbox/_next"

Link = types.ResourceLink | types.TextContent


def written(text: str) -> str:
    """``text`` with each address in the request's prefix (GW-11), as kubed-mcp writes
    a path B result's; ``text`` itself with no prefix."""
    return gateway.prefixed(text, gateway.prefix())


def task_link(task_id: str) -> list[Link]:
    """The task a result left still working: read it with ``?wait=30``."""
    return resource_link(
        f"a2a://tasks/{task_id}",
        title="Task",
        description=TASK_HINT,
        mime_type=JSON,
        annotations=AUDIENCE,
    )


def inbox_link(count: int) -> list[Link]:
    """The member's ``_next`` cursor, with how many messages it has not given yet."""
    return resource_link(
        NEXT,
        title="Next message",
        description=INBOX_HINT.format(count=count),
        mime_type=JSON,
        annotations=AUDIENCE,
    )


async def links(hub: Hub, caller: Caller, view: TaskView) -> list[Link]:
    """What ``view``'s caller reads next (MCP-33): the task while it is ``submitted``
    or ``working``, then ``_next`` for a proven member with mail ``_next`` has not
    given. A caller that only names a member is never counted.

    A hint never fails the send it follows, which the hub has already accepted: a
    count that fails leaves its link out, and any other failure leaves every link
    out. Either is one WARNING naming its type, never its text. Cancellation
    propagates."""
    try:
        return await _links(hub, caller, view)
    except anyio.get_cancelled_exc_class():
        raise
    except Exception as exc:  # noqa: BLE001 - a hint never fails the send
        log.warning("a send's links failed (%s)", type(exc).__name__)
        return []


async def _links(hub: Hub, caller: Caller, view: TaskView) -> list[Link]:
    found: list[Link] = []
    if view.state in (TaskState.SUBMITTED, TaskState.WORKING):
        found += task_link(view.task_id)
    if not caller.bound:
        return found
    try:
        count = await hub.unread(caller.tenant, caller.agent)
    except anyio.get_cancelled_exc_class():
        raise
    except Exception as exc:  # noqa: BLE001 - a hint never fails the send
        log.warning("a send's inbox count failed (%s)", type(exc).__name__)
        return found
    if count > 0:
        found += inbox_link(count)
    return found


def result(view: TaskView, found: list[Link]) -> ToolResult:
    """``send_message``'s result (MCP-11): the view's JSON, then ``found``; the view
    alone is ``structuredContent``."""
    text = types.TextContent(type="text", text=view.model_dump_json())
    return ToolResult(
        content=[text, *found], structured_content=view.model_dump(mode="json")
    )
