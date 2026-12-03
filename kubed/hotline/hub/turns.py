"""Where a turn runs: Docket, never a request handler (STA-6 to STA-8).

``Turns`` is how the hub queues and cancels a turn. The function it queues is
``hub.work.turn``.
"""

from __future__ import annotations

from ..upstream.state import Docket

_ISSUE = "kubed-io/hotline#6"


def turn_key(task_id: str, number: int) -> str:
    """The Docket key of one turn, which is also the task's ``runner_key``."""
    return f"turn:{task_id}:{number}"


class Turns:
    def __init__(self, docket: Docket) -> None:
        self._docket = docket

    async def enqueue(self, task_id: str, number: int) -> str:
        """Queues ``work.turn(task_id, number)`` under ``turn_key``; returns the key."""
        raise NotImplementedError(f"STA-7: {_ISSUE}")

    async def cancel(self, key: str) -> None:
        """Cancels a queued or running turn, on whichever replica has it (STA-13)."""
        raise NotImplementedError(f"STA-13: {_ISSUE}")
