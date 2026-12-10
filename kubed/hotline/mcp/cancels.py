"""``tasks/cancel`` of an MCP task path A parked at an input (MCP-17, STA-13).

A parked task's leg has ended: fastmcp-tasks' ``tasks/cancel`` marks the MCP task
cancelled and cancels an execution that already completed, so nothing in Hotline
hears it. This middleware does: once fastmcp-tasks' handler succeeds, the park
index (``TaskRecords.parked``) names the Hotline task and its caller, and
``Hub.cancel_parked`` acts on it. A task still waiting on its input is only
dismissed (Dr K, 2026-12-10); one that moved on since it parked is cancelled. A
running leg's cancel needs none of this: Docket cancels it, in ``deliver``.

It never fails the cancel the client sent: any error is one warning naming its
type. The tenant is the request's (``tenant_of``), so another tenant's header
finds no index and changes nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from kubed.mcp import Middleware

from ..caller import tenant_of

if TYPE_CHECKING:
    from ..hub import Hub

log = logging.getLogger(__name__)

CANCEL = "tasks/cancel"


class TaskCancels(Middleware):
    """Carries a client's ``tasks/cancel`` to the hub. ``hub`` resolves the ``Hub``
    on use: a middleware is added at registration, before the container builds
    anything."""

    def __init__(self, hub: Callable[[], Awaitable[Hub]]) -> None:
        self._hub = hub

    async def on_request(self, context: Any, call_next: Any) -> Any:
        result = await call_next(context)
        if context.method != CANCEL:
            return result
        message = context.message
        task_id = message.get("taskId") if isinstance(message, Mapping) else None
        if not isinstance(task_id, str):
            return result
        try:
            await (await self._hub()).cancel_parked(tenant_of(), task_id)
        except Exception as exc:  # noqa: BLE001 - the client's cancel stands
            log.warning("a parked task's cancel failed (%s)", type(exc).__name__)
        return result
