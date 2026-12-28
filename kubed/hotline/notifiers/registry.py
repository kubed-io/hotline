"""The configured notifier entries, and which of them cover a name (MAIL-41)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from ..domain import Notification
from .base import Notifier, NotifierConfig

# Builds the notifier of a kind. The component passes the container's own loader, so
# a notifier is built once, with what its __init__ asks for.
Build = Callable[[str], Awaitable[Notifier]]


class NotifierRegistry:
    """The ``notifiers`` entries, in config order. It only matches ``addresses``: a
    configured agent's name never gets a box (MAIL-41), so coverage is never asked
    for one.

    A notifier is built on its first send, so a kind nobody configured is never
    built.
    """

    def __init__(
        self,
        entries: Sequence[NotifierConfig],
        build: Build,
        *,
        claimed: frozenset[str] = frozenset(),
    ) -> None:
        self._entries = tuple(entries)
        self._build = build
        self._claimed = claimed

    @property
    def entries(self) -> tuple[NotifierConfig, ...]:
        """Every entry, in config order."""
        return self._entries

    def covering(self, namespace: str, name: str) -> list[tuple[int, NotifierConfig]]:
        """Each entry whose ``addresses`` cover ``namespace/name``, with its index,
        in config order. A namespace a live source claims is covered by none
        (MAIL-42)."""
        if namespace in self._claimed:
            return []
        return [
            (index, entry)
            for index, entry in enumerate(self._entries)
            if entry.selection.matches(namespace, name)
        ]

    def covers(self, namespace: str, name: str) -> bool:
        """Some entry covers ``namespace/name``."""
        return bool(self.covering(namespace, name))

    def listeners(self, namespace: str, name: str) -> set[str]:
        """The ``listener`` of each entry that covers ``namespace/name`` and names
        one (MAIL-26, CFG-19)."""
        return {
            entry.listener
            for _, entry in self.covering(namespace, name)
            if entry.listener is not None
        }

    async def send(self, index: int, notification: Notification) -> None:
        """``notification`` through the entry at ``index``. A failure raises, and
        the caller logs it (MAIL-38). ``IndexError`` for no such entry."""
        entry = self._entries[index]
        notifier = await self._build(entry.kind)
        await notifier.notify(entry, notification)
