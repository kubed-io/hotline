"""Fakes shared by the hub's tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


class FakeDocket:
    """Stands for ``Docket``: records what is added and cancelled.

    ``add(fn, key=...)`` returns a callable that records ``(key, args)``. Given
    ``run``, it also schedules ``run(*args, key)`` as an asyncio task kept by key,
    which ``cancel(key)`` cancels.
    """

    def __init__(self, run: Callable[..., Awaitable[Any]] | None = None) -> None:
        self.added: list[tuple[str, tuple]] = []
        self.cancelled: list[str] = []
        self.tasks: dict[str, asyncio.Task] = {}
        self._run = run

    def add(self, function: Callable[..., Any], *, key: str) -> Callable[..., Any]:
        async def call(*args: Any) -> None:
            self.added.append((key, args))
            if self._run is not None and key not in self.tasks:
                self.tasks[key] = asyncio.ensure_future(self._run(*args, key))

        return call

    async def cancel(self, key: str) -> None:
        self.cancelled.append(key)
        task = self.tasks.get(key)
        if task is not None:
            task.cancel()
