"""How often a client polls a path A send (MCP-44).

fastmcp-tasks answers every ``tasks/get`` of a task with the interval its tool was
registered with. That is right for an agent's reply, which takes seconds, and not for
mail, which may take hours. A client keeps to the interval of the latest answer, so
this middleware writes the hub's (``Hub.poll_after``) into the answer of a task still
working.

It never fails the poll: on any error the answer goes out as it came, with one warning
naming the error's type. The tenant is the request's (``tenant_of``).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from kubed.mcp import Middleware

from ..caller import tenant_of

if TYPE_CHECKING:
    from ..hub import Hub

log = logging.getLogger(__name__)

GET = "tasks/get"


def _now() -> datetime:
    return datetime.now(UTC)


class TaskPolls(Middleware):
    """Writes the hub's interval into a ``tasks/get`` answer. ``hub`` resolves the
    ``Hub`` on use, as ``TaskCancels``'s does."""

    def __init__(self, hub: Callable[[], Awaitable[Hub]]) -> None:
        self._hub = hub

    async def on_request(self, context: Any, call_next: Any) -> Any:
        answer = await call_next(context)
        if context.method != GET or not isinstance(answer, Mapping):
            return answer
        if answer.get("status") != "working":
            return answer
        try:
            waited = _now() - datetime.fromisoformat(answer["createdAt"])
            seconds = await (await self._hub()).poll_after(
                tenant_of(), answer["taskId"], waited.total_seconds()
            )
        except Exception as exc:  # noqa: BLE001 - the client's poll stands
            log.warning("a poll's interval wasn't set (%s)", type(exc).__name__)
            return answer
        return {**answer, "pollIntervalMs": int(seconds * 1000)}
