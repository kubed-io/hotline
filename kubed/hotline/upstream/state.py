"""``Store``, ``Bus`` and ``Docket`` as Hotline uses them, until kubed-mcp ships them.

The protocols carry only the methods Hotline calls, with kubed-mcp's signatures
(STO-4, STO-6, BUS-2, BUS-4, BUS-5, QUE-2). ``register_awaited`` puts a placeholder
under each key, so everything that depends on them resolves and the first *use* says
which release it waits for.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

Json = Any


class Store(Protocol):
    """Records by key, with a compare-and-set (STO-4 to STO-8)."""

    DELETE: ClassVar[Any]
    KEEP: ClassVar[Any]

    async def get(self, key: str) -> Json | None: ...

    async def get_many(self, keys: Sequence[str]) -> list[Json | None]: ...

    async def put(
        self, key: str, value: Json, *, ttl: float | None = None, notify: bool = False
    ) -> None: ...

    async def update(
        self,
        key: str,
        fn: Callable[[Json | None], Json | Awaitable[Json]],
        *,
        ttl: float | None = None,
        create: bool = False,
        notify: bool = False,
    ) -> Json | None: ...

    async def delete(self, key: str, *, notify: bool = False) -> bool: ...

    async def touch(self, key: str, ttl: float | None) -> None: ...


class Bus(Protocol):
    """Telling whoever listens now that something changed (BUS-2 to BUS-4)."""

    async def publish(self, topic: str, message: Json) -> int: ...

    def listen(
        self, topic: str
    ) -> AbstractAsyncContextManager[AsyncIterator[Json]]: ...

    async def wait_for(
        self,
        topic: str,
        check: Callable[[], Awaitable[Any | None]],
        *,
        timeout: float,
    ) -> Any | None: ...


class Docket(Protocol):
    """The server's work queue, as Docket itself is called (QUE-2)."""

    def add(
        self, function: Callable[..., Awaitable[Any]], *, key: str | None = None
    ) -> Callable[..., Awaitable[Any]]: ...

    async def cancel(self, key: str) -> None: ...


class _Awaited:
    """Stands where an unreleased kubed-mcp object will be. Any use of it says so."""

    def __init__(self, what: str, issue: str) -> None:
        self._what, self._issue = what, issue

    def __getattr__(self, name: str) -> Any:
        raise NotImplementedError(
            f"{self._what}.{name} needs kubed-mcp's {self._what}: {self._issue}"
        )


def register_awaited(mcp: QuickMCP) -> None:
    """Registers the placeholders. Goes when kubed-mcp registers the real ones."""
    mcp.singleton(Store, instance=_Awaited("Store", "kubed-io/quick-mcp#110"))
    mcp.singleton(Bus, instance=_Awaited("Bus", "kubed-io/quick-mcp#112"))
    mcp.singleton(Docket, instance=_Awaited("Docket", "kubed-io/quick-mcp#111"))
