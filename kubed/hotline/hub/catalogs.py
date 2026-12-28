"""The catalogs Hotline reads (BCK-40): ``Catalogs`` reads one catalog into its
source's stored set, on a Docket timer per catalog, keyed ``l:<catalog>:read``, so one
replica reads it at a time. ``LiveAgents`` carries the set into every replica (STA-20).

A read never fails what called it: a failure is one WARNING naming the catalog and a
fixed word, and the stored set stays. Nothing here logs a URL, a body or a credential.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import anyio
import httpx2
from kubed.mcp.tasks import Docket

from ..backends.base import NoCredential, auth_headers
from ..backends.catalog import CATALOG_MAX, CatalogEntry, CatalogUnread, parse_catalog
from ..config import HotlineConfig
from ..domain import NoScheduler
from .records import LiveRecords, live_read_key
from .turns import resolved

log = logging.getLogger(__name__)

# Seconds between two arms while Docket doesn't resolve yet, and once it has (BCK-40).
ARM_RETRY = 1.0
ARM_EVERY = 60.0
# What a read asks for (BCK-40).
ACCEPT = "application/ai-catalog+json, application/json"
# The name of the one task that arms every catalog's timer.
TASK_NAME = "hotline:catalogs"


def _kind(exc: Exception) -> str:
    """The fixed word a failed read's WARNING gives (BCK-40)."""
    if isinstance(exc, CatalogUnread):
        return exc.kind
    if isinstance(exc, NoCredential):
        return "NoCredential"
    return type(exc).__name__


class Catalogs:
    """The config's catalogs, each read on its own Docket timer. ``docket`` is lazy:
    Docket resolves only while the server serves (as ``Jobs``'s does)."""

    def __init__(
        self,
        client: httpx2.AsyncClient,
        records: LiveRecords,
        config: HotlineConfig,
        docket: Callable[[], Awaitable[Docket]],
    ) -> None:
        self._client = client
        self._records = records
        self._docket = docket
        self._catalogs = {catalog.name: catalog for catalog in config.catalogs}
        # Only a catalog's own backend is read: the root's check holds that it is an
        # ``a2a`` entry, while another kind's entry may have no ``timeout``.
        backends = {backend.name: backend for backend in config.backends}
        self._timeouts = {
            catalog.name: backends[catalog.backend].timeout
            for catalog in config.catalogs
        }
        # Counted as ``LiveAgents`` counts its starts: the first starts the task, and
        # the last stop ends it.
        self._starts = 0
        self._task: asyncio.Task[None] | None = None

    async def read(self, name: str) -> bool:
        """Reads the catalog ``name`` and replaces its stored set with what it takes:
        True when that wrote, False when the set was the same or the read failed,
        which writes nothing. Raises nothing but a cancellation."""
        try:
            catalog = self._catalogs[name]
            parsed = parse_catalog(await self._fetch(catalog), catalog)
            if parsed.skipped:
                counts = ", ".join(
                    f"{k} {n}" for k, n in sorted(parsed.skipped.items())
                )
                log.info("catalog %s: skipped %s", name, counts)
            return await self._records.replace(name, parsed.agents)
        except Exception as exc:  # noqa: BLE001 - the stored set stays (BCK-40)
            log.warning("catalog %s: not read (%s)", name, _kind(exc))
            return False

    async def _fetch(self, catalog: CatalogEntry) -> bytes:
        """The catalog's body: one ``GET`` within its backend's ``timeout``, following
        no redirect, a ``200`` only, read up to ``CATALOG_MAX`` bytes.

        Raises:
            NoCredential: its token found nothing; nothing is sent.
            CatalogUnread: ``HTTP <status>`` or ``TooLarge``.
            TimeoutError: past ``timeout``.
        """
        headers = {"Accept": ACCEPT, **auth_headers(catalog.auth)}
        timeout = self._timeouts[catalog.name]
        # The client's own default would cut each phase at 5 s: ``timeout`` bounds it.
        with anyio.fail_after(timeout):
            async with self._client.stream(
                "GET",
                catalog.url,
                headers=headers,
                follow_redirects=False,
                timeout=timeout,
            ) as response:
                if response.status_code != 200:
                    raise CatalogUnread(f"HTTP {response.status_code}")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) > CATALOG_MAX:
                        raise CatalogUnread("TooLarge")
                return bytes(body)

    async def run(self, name: str) -> None:
        """A catalog's timer: reads it, then arms its next read ``every`` seconds
        out, whether the read wrote or failed. A catalog this replica doesn't declare
        reads nothing and arms nothing."""
        from . import work

        catalog = self._catalogs.get(name)
        if catalog is None:
            return
        try:
            await self.read(name)
        finally:
            try:
                when = datetime.now(UTC) + timedelta(seconds=catalog.every)
                await (await resolved(self._docket)).replace(
                    work.read_catalog, when=when, key=live_read_key(name)
                )(name)
            except Exception as exc:  # noqa: BLE001 - ``arm`` starts it again
                log.warning(
                    "catalog %s: its next read wasn't armed (%s)",
                    name,
                    type(exc).__name__,
                )

    async def arm(self) -> None:
        """A timer due now for each catalog, added only where none under its key is
        scheduled or running (Docket's ``add``), so a chain is never doubled.

        Raises:
            NoScheduler: Docket doesn't resolve here.
        """
        from . import work

        docket = await resolved(self._docket)
        for name in self._catalogs:
            await docket.add(
                work.read_catalog, when=datetime.now(UTC), key=live_read_key(name)
            )(name)

    async def start(self) -> None:
        """Arms the catalogs' timers in one task while serving. No catalog, no
        task."""
        if not self._catalogs:
            return
        self._starts += 1
        if self._task is None:
            self._task = asyncio.create_task(self._arming(), name=TASK_NAME)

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

    async def _arming(self) -> None:
        """``arm`` every ``ARM_RETRY`` seconds until Docket resolves, then every
        ``ARM_EVERY``, so a broken chain starts again within a minute (BCK-40)."""
        while True:
            pause = ARM_EVERY
            try:
                await self.arm()
            except NoScheduler:
                pause = ARM_RETRY
            except Exception as exc:  # noqa: BLE001 - the next round arms again
                log.warning(
                    "catalogs: their reads weren't armed (%s)", type(exc).__name__
                )
            await anyio.sleep(pause)
