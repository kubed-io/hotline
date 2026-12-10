"""A task's input timeout (STA-16): the ``input:`` Docket timer.

Armed before a turn writes ``input_required``, it fails a task still waiting on that
turn's inputs after ``hub.input_timeout`` (``Hub.input_lapsed``). Its key carries the
tenant and the turn, so a later turn's wait gets a timer of its own.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

from kubed.mcp.tasks import Docket

from ..domain import tenant_key
from .turns import resolved


def input_key(tenant: str, task_id: str, turn: int) -> str:
    """The Docket key of a task's ``input:`` timer for ``turn``, under its tenant."""
    # Joined, not an f-string: the f-string's text would match the guard that only
    # ``tenant_key`` formats a tenant segment (``test_tenants``).
    return tenant_key(tenant, ":".join(("input", task_id, str(turn))))


class InputTimers:
    """The input timeout's Docket timers. ``docket`` is lazy: Docket resolves only
    while the server serves (as ``Turns``'s does)."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def schedule(
        self, tenant: str, task_id: str, turn: int, when: datetime
    ) -> None:
        """Queues ``work.input_lapse`` for ``when`` under the tenant's
        ``input:<task_id>:<turn>``. A timer under the key already is kept."""
        from . import work

        await (await resolved(self._docket)).add(
            work.input_lapse, when=when, key=input_key(tenant, task_id, turn)
        )(tenant, task_id, turn)
