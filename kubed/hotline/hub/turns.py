"""Where a turn runs: Docket, never a request handler (STA-6 to STA-8).

``Turns`` is how the hub queues and cancels a turn. The function it queues is
``hub.work.turn``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from kubed.mcp.tasks import Docket

from ..domain import NoScheduler, tenant_key


def turn_key(tenant: str, task_id: str, number: int) -> str:
    """The Docket key of one turn, which is also the task's ``runner_key``:
    ``t:<tenant>:turn:<task_id>:<n>``."""
    return tenant_key(tenant, f"turn:{task_id}:{number}")


NO_SCHEDULER = "there is no scheduler here: Docket resolves only while a server serves"


async def resolved(docket: Callable[[], Awaitable[Docket]]) -> Docket:
    """The Docket, or ``NoScheduler`` where none resolves: only a serving server has
    one, and ``hotline member`` on the store has none."""
    try:
        return await docket()
    except LookupError:
        raise NoScheduler(NO_SCHEDULER) from None


class Turns:
    """``docket`` is lazy: Docket resolves only while the server serves, and the hub
    resolves outside it."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def ready(self) -> None:
        """Raises ``NoScheduler`` when Docket can't be had, before anything is
        written for a send that would queue on it."""
        await resolved(self._docket)

    async def enqueue(self, tenant: str, task_id: str, number: int) -> str:
        """Queues ``work.turn(tenant, task_id, number)`` under ``turn_key``; returns
        the key. The worker runs it in that tenant. Docket ignores a key that exists
        already."""
        from . import work

        key = turn_key(tenant, task_id, number)
        await (await resolved(self._docket)).add(work.turn, key=key)(
            tenant, task_id, number
        )
        return key

    async def cancel(self, key: str) -> None:
        """Cancels a queued or running turn, best effort (STA-13)."""
        await (await self._docket()).cancel(key)
