"""A pending task's Docket timers (BCK-32, STA-19): ``check:``, ``job:`` and ``unjob:``.

A background turn's pending result lets go of its worker; these carry the task on any
replica. ``check:`` reads where the job stands (BCK-33), ``job:`` ends a job that
outlived its ``job_timeout`` (BCK-34), and ``unjob:`` tells the backend, once, to cancel
a job whose task ended other than with its result (BCK-16). Each key carries the
tenant and the turn, so a later turn's job gets timers of its own.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from kubed.mcp.tasks import Docket

from ..domain import tenant_key
from .turns import resolved

log = logging.getLogger(__name__)

# The pauses before each check of a pending job, in seconds (BCK-33): the first comes
# ``PAUSES[0]`` after the pending result, and the last repeats.
PAUSES = (2.0, 4.0, 8.0, 16.0, 32.0, 60.0)
# The longest pause an agent's ``check_after`` gets (BCK-33).
MAX_PAUSE = 60.0
# How many checks a task gets while its pending write hasn't landed (BCK-33).
EARLY_CHECKS = 3


def pause(attempt: int, after: float | None = None) -> float:
    """The seconds before the check after an unfinished ``attempt`` (BCK-33): the
    agent's ``after`` when it asked for one, within ``[PAUSES[0], MAX_PAUSE]`` (a
    ``Retry-After`` years out is inf), else ``PAUSES[min(attempt, 5)]``."""
    if after is None or math.isnan(after):
        return PAUSES[min(attempt, len(PAUSES) - 1)]
    return min(max(after, PAUSES[0]), MAX_PAUSE)


def _key(tenant: str, kind: str, task_id: str, turn: int) -> str:
    # Joined, not an f-string, as ``input_key`` is.
    return tenant_key(tenant, ":".join((kind, task_id, str(turn))))


def check_key(tenant: str, task_id: str, turn: int) -> str:
    """The Docket key of a pending task's next check:
    ``t:<tenant>:check:<task_id>:<turn>``."""
    return _key(tenant, "check", task_id, turn)


def job_key(tenant: str, task_id: str, turn: int) -> str:
    """The Docket key of a pending task's job limit:
    ``t:<tenant>:job:<task_id>:<turn>``."""
    return _key(tenant, "job", task_id, turn)


def unjob_key(tenant: str, task_id: str, turn: int) -> str:
    """The Docket key of a job's one cancel: ``t:<tenant>:unjob:<task_id>:<turn>``."""
    return _key(tenant, "unjob", task_id, turn)


class Jobs:
    """A pending task's Docket timers. ``docket`` is lazy: Docket resolves only while
    the server serves (as ``Turns``'s does).

    ``arm`` and ``check_now`` raise, for their caller to decide; every other method is
    best effort, a failure one warning naming its type."""

    def __init__(self, docket: Callable[[], Awaitable[Docket]]) -> None:
        self._docket = docket

    async def arm(
        self, tenant: str, task_id: str, turn: int, deadline: datetime
    ) -> None:
        """The ``job:`` timer at ``deadline`` (a timer under the key already is
        kept), then the first ``check:`` ``PAUSES[0]`` out (BCK-32)."""
        from . import work

        docket = await resolved(self._docket)
        await docket.add(
            work.job_lapse, when=deadline, key=job_key(tenant, task_id, turn)
        )(tenant, task_id, turn)
        await self._check(docket, tenant, task_id, turn, 1, PAUSES[0])

    async def recheck(
        self, tenant: str, task_id: str, turn: int, attempt: int, after: float
    ) -> None:
        """Check ``attempt`` ``after`` seconds out, in place of the check there."""
        try:
            docket = await resolved(self._docket)
            await self._check(docket, tenant, task_id, turn, attempt, after)
        except Exception as exc:  # noqa: BLE001 - the job limit still ends it (BCK-34)
            log.warning(
                "task %s: its next check wasn't armed (%s)", task_id, type(exc).__name__
            )

    async def check_now(
        self, tenant: str, task_id: str, turn: int, attempt: int = 1
    ) -> None:
        """Check ``attempt`` now, in place of the check there (BCK-35)."""
        docket = await resolved(self._docket)
        await self._check(docket, tenant, task_id, turn, attempt, 0.0)

    async def unjob(self, tenant: str, task_id: str, turn: int) -> None:
        """Queues the job's one cancel (BCK-16) under ``unjob_key``."""
        from . import work

        try:
            await (await resolved(self._docket)).add(
                work.unjob, key=unjob_key(tenant, task_id, turn)
            )(tenant, task_id, turn)
        except Exception as exc:  # noqa: BLE001 - the task's end stands
            log.warning(
                "task %s: its job's cancel wasn't queued (%s)",
                task_id,
                type(exc).__name__,
            )

    async def drop(
        self,
        tenant: str,
        task_id: str,
        turn: int,
        *,
        check: bool = False,
        limit: bool = False,
    ) -> None:
        """Cancels the ``check:`` timer, the ``job:`` timer, or both. Never the one
        its caller runs in: Docket's cancel cuts a running execution (BCK-32)."""
        keys = [
            *([check_key(tenant, task_id, turn)] if check else []),
            *([job_key(tenant, task_id, turn)] if limit else []),
        ]
        if not keys:
            return
        try:
            docket = await resolved(self._docket)
            for key in keys:
                await docket.cancel(key)
        except Exception as exc:  # noqa: BLE001 - a late timer finds the task ended
            log.warning(
                "task %s: its job's timers weren't cancelled (%s)",
                task_id,
                type(exc).__name__,
            )

    @staticmethod
    async def _check(
        docket: Docket,
        tenant: str,
        task_id: str,
        turn: int,
        attempt: int,
        after: float,
    ) -> None:
        from . import work

        when = datetime.now(UTC) + timedelta(seconds=after)
        await docket.replace(
            work.check_job, when=when, key=check_key(tenant, task_id, turn)
        )(tenant, task_id, turn, attempt)
