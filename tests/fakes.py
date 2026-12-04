"""Fakes shared by the hub's tests."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from kubed.hotline.backends import Backend, BackendTask, Progress, TurnResult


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


class Scripted(Backend):
    """A backend that plays ``results`` in order, one per ``send`` or ``answer``.

    Each call is recorded first: ``sent`` holds the texts, ``answered`` the
    ``(input_id, approve, reason)`` of each answer, ``cancelled`` the task ids. Then
    the call waits on ``gate`` when given, and raises ``raises`` when given. Installed
    with ``app.override(OpenAIResponsesBackend, scripted)``.
    """

    kind = "scripted"

    def __init__(
        self,
        results: list[TurnResult],
        gate: asyncio.Event | None = None,
        raises: Exception | None = None,
    ) -> None:
        self.results = list(results)
        self.gate = gate
        self.raises = raises
        self.sent: list[str] = []
        self.answered: list[tuple[str, bool, str | None]] = []
        self.cancelled: list[str] = []

    async def _next(self) -> TurnResult:
        if self.gate is not None:
            await self.gate.wait()
        if self.raises is not None:
            raise self.raises
        return self.results.pop(0)

    async def send(
        self,
        agent: Any,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        self.sent.append(text)
        return await self._next()

    async def answer(
        self,
        agent: Any,
        task: BackendTask,
        input_id: str,
        approve: bool,
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        self.answered.append((input_id, approve, reason))
        return await self._next()

    async def cancel(self, agent: Any, task: BackendTask) -> None:
        self.cancelled.append(task.task_id)
