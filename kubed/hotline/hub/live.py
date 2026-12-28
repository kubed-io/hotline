"""The live sets in memory (STA-20): ``LiveAgents`` moves each declared source's stored
set into the ``BackendRegistry`` before the server serves, again on each ``changed:``
message of its record, and every ``LIVE_RELOAD`` seconds whatever it hears.

A load never fails what called it: a failure is one warning naming the source and its
type, and the set in memory stays as it was.
"""

from __future__ import annotations

import asyncio
import logging

import anyio
from kubed.mcp.bus import Bus

from ..backends.live import LiveSources
from ..backends.registry import BackendRegistry
from .records import LiveRecords, live_agents_topic

log = logging.getLogger(__name__)

# Seconds between two loads of a source's set when nothing is heard (STA-20).
LIVE_RELOAD = 30
# The name of the one task that follows every source.
TASK_NAME = "hotline:live-agents"


class LiveAgents:
    """Each declared source's live set, read from its record into the registry."""

    def __init__(
        self,
        records: LiveRecords,
        bus: Bus,
        backends: BackendRegistry,
        sources: LiveSources,
    ) -> None:
        self._records = records
        self._bus = bus
        self._backends = backends
        self._names = tuple(source.name for source in sources)
        # kubed-mcp may start a component again before its stop (its ``Component``):
        # a start counts once its loads are done, so a cancelled one leaves nothing;
        # the first starts the task, and the last stop ends it.
        self._starts = 0
        self._task: asyncio.Task[None] | None = None

    async def load(self, source: str) -> None:
        """Reads ``source``'s record and hands it to the registry."""
        try:
            self._backends.replace_live(source, await self._records.read(source))
        except Exception as exc:  # noqa: BLE001 - the set in memory stays (STA-20)
            log.warning(
                "source %s: its live set wasn't loaded (%s)", source, type(exc).__name__
            )

    async def start(self) -> None:
        """Loads every source, then follows them all in one task. No source, no
        task."""
        if not self._names:
            return
        for name in self._names:
            await self.load(name)
        self._starts += 1
        if self._task is None:
            self._task = asyncio.create_task(self._follow_all(), name=TASK_NAME)

    async def stop(self) -> None:
        """The last stop cancels the task and waits for it to end."""
        if not self._starts:
            return
        self._starts -= 1
        if self._starts or self._task is None:
            return
        task, self._task = self._task, None
        task.cancel()
        await asyncio.wait({task})

    async def _follow_all(self) -> None:
        async with anyio.create_task_group() as group:
            for name in self._names:
                group.start_soon(self._follow, name)

    async def _follow(self, source: str) -> None:
        """One round after another: each loads at its start and on each message, and
        lasts ``LIVE_RELOAD`` seconds, slept out when the bus ends it early (closed or
        failed), so the loop never spins."""
        topic = live_agents_topic(source)

        async def check() -> None:
            await self.load(source)

        while True:
            began = anyio.current_time()
            try:
                await self._bus.wait_for(topic, check, timeout=LIVE_RELOAD)
            except Exception as exc:  # noqa: BLE001 - the next round listens again
                log.warning(
                    "source %s: its record wasn't heard (%s)",
                    source,
                    type(exc).__name__,
                )
            elapsed = anyio.current_time() - began
            await anyio.sleep(max(0.0, LIVE_RELOAD - elapsed))
