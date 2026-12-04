"""``Docket`` as Hotline uses it, until kubed-mcp's tasks component ships it.

The protocol carries only the methods Hotline calls, with kubed-mcp's signatures
(QUE-2). ``register_awaited`` puts a placeholder under the key, so everything that
depends on it resolves and the first *use* says which release it waits for (#6).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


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
    mcp.singleton(Docket, instance=_Awaited("Docket", "kubed-io/quick-mcp#111"))
