"""What a ``send_message`` result says to read next (MCP-33), what a task still running
says on MCP (MCP-13, MCP-18), and Hotline's own writes of the gateway prefix (GW-11).

A result is the ``TaskView`` JSON, then a link to read: the task while it still works.
The link is kubed-mcp's ``resource_link``: a ``ResourceLink`` and its line of text,
both in the request's prefix (RES-11). A hint never fails the send.

kubed-mcp writes no path A result and no path A ``ToolError`` (0.13 writes a direct
call's, GW-17), so an address Hotline puts in its own text goes through ``written``.
kubed-mcp's write is idempotent, so path B's second write leaves it as it is.
"""

from __future__ import annotations

import logging

import anyio
from kubed.mcp import ToolResult, gateway
from kubed.mcp.protocol import types
from kubed.mcp.resources import resource_link

from ..domain import TaskState
from ..views import TaskView

log = logging.getLogger(__name__)

# MCP-13: a task still running, read or returned. A template: ``still_working``
# writes it in the request's prefix (GW-11), as kubed-mcp writes no path A result.
STILL_WORKING = "Still working; read a2a://tasks/{task_id}?wait=30 for completion."
# In its place for mail that needs no answer (MAIL-43): there is nothing to wait for.
DELIVERED = "Delivered: it needs no answer, and completes when it is read."
# The states MCP-13 returns with ``STILL_WORKING``.
RUNNING = frozenset({TaskState.SUBMITTED, TaskState.WORKING})

JSON = "application/json"
AUDIENCE = {"audience": ["assistant"]}
TASK_HINT = (
    "still working; read it with ?wait=30 for its next change, and never resend."
)

Link = types.ResourceLink | types.TextContent


def written(text: str) -> str:
    """``text`` with each address in the request's prefix (GW-11), as kubed-mcp writes
    a path B result's; ``text`` itself with no prefix."""
    return gateway.prefixed(text, gateway.prefix())


def still_working(view: TaskView, *, needs_answer: bool = True) -> TaskView:
    """``view``, its status ``STILL_WORKING`` after its own while it runs (MCP-13,
    MCP-18), or ``DELIVERED`` when its task's ``needs_answer`` is false. Only the hint
    is written: the own status may be a backend's text."""
    if view.state not in RUNNING:
        return view
    if not needs_answer:
        return view.model_copy(update={"status_message": DELIVERED})
    hint = written(STILL_WORKING.format(task_id=view.task_id))
    own = (view.status_message or "").rstrip()
    if not own:
        shown = hint
    elif own.endswith((".", "!", "?")):
        shown = f"{own} {hint}"
    else:
        shown = f"{own}. {hint}"
    return view.model_copy(update={"status_message": shown})


def task_link(task_id: str) -> list[Link]:
    """The task a result left still working: read it with ``?wait=30``."""
    return resource_link(
        f"a2a://tasks/{task_id}",
        title="Task",
        description=TASK_HINT,
        mime_type=JSON,
        annotations=AUDIENCE,
    )


async def links(view: TaskView) -> list[Link]:
    """What ``view``'s caller reads next (MCP-33): the task while it is ``submitted``
    or ``working``.

    A hint never fails the send it follows, which the hub has already accepted: a
    failure leaves the link out, as one WARNING naming its type, never its text.
    Cancellation propagates."""
    try:
        return await _links(view)
    except anyio.get_cancelled_exc_class():
        raise
    except Exception as exc:  # noqa: BLE001 - a hint never fails the send
        log.warning("a send's links failed (%s)", type(exc).__name__)
        return []


async def _links(view: TaskView) -> list[Link]:
    if view.state in RUNNING:
        return task_link(view.task_id)
    return []


def result(view: TaskView, found: list[Link]) -> ToolResult:
    """``send_message``'s result (MCP-11): the view's JSON, then ``found``; the view
    alone is ``structuredContent``."""
    text = types.TextContent(type="text", text=view.model_dump_json())
    return ToolResult(
        content=[text, *found], structured_content=view.model_dump(mode="json")
    )
