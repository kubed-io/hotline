"""The hub: the one service every front door calls.

MCP tools, A2A methods and HTTP routes each translate their own wire into a
``SendRequest`` or a task id, call a method here, and translate the ``TaskRecord``
that comes back. The rules about who may send what to which task (MCP-9) are written
here and nowhere else. A refusal is a ``domain.HotlineError``.

How a message becomes a reply::

    accept()   validate, then create the task or take the answer        any replica
    start()    queue the turn on Docket                                 any replica
    run_turn() claim the task, call the backend, store the result       a worker
    wait()     return when the task changes                             any replica

``send`` is accept, start and wait: what a plain call does (path B, MCP-13). An MCP
task runs accept and ``run_turn`` inside its own execution and never waits on a
second queued task (path A, STA-7).
"""

from __future__ import annotations

from ..backends import BackendRegistry
from ..config import HubSettings
from ..domain import SendRequest, TaskPage, TaskQuery, TaskRecord
from .directory import Directory
from .records import TaskRecords
from .turns import Turns

_ISSUE = "kubed-io/hotline#6"


class Hub:
    def __init__(
        self,
        settings: HubSettings,
        directory: Directory,
        backends: BackendRegistry,
        records: TaskRecords,
        turns: Turns,
    ) -> None:
        self.settings = settings
        self.directory = directory
        self._backends = backends
        self._records = records
        self._turns = turns

    def clamp_wait(self, wait_seconds: float | None) -> float:
        """``wait_seconds`` within ``[0, max_wait]``; ``default_wait`` when None."""
        raise NotImplementedError(f"MCP-10: {_ISSUE}")

    async def accept(
        self, caller: str, request: SendRequest, *, task_id: str | None = None
    ) -> TaskRecord:
        """Validates ``request`` and records it: a new task, or an answer on one.

        ``task_id`` is the id minted before the work was deferred (STA-10); a record
        already under it is returned as it is.

        Raises:
            HotlineError: one of MCP-9's refusals, by its type.
        """
        raise NotImplementedError(f"MCP-9, STA-3, STA-10: {_ISSUE}")

    async def start(self, task: TaskRecord) -> None:
        """Queues the task's next turn (STA-7)."""
        raise NotImplementedError(f"STA-7: {_ISSUE}")

    async def run_turn(self, task_id: str, number: int, *, runner: str) -> TaskRecord:
        """Runs one turn to its result and stores it.

        Claims the task for ``runner`` before sending, and never sends a turn twice:
        a redelivered turn is marked failed (STA-9, STA-11). Stores the backend's
        cursor on the context, or forgets the context (BCK-19). Whatever backend
        answered, its ``status_message`` is stored with URL userinfo and the entry's
        secrets removed (BCK-15).
        """
        raise NotImplementedError(f"STA-9, STA-11, BCK-15, BCK-19: {_ISSUE}")

    async def send(
        self, caller: str, request: SendRequest, *, wait: float | None = None
    ) -> TaskRecord:
        """Accepts, starts and waits up to ``wait`` seconds. A task still working
        then is returned as it is, never as an error (MCP-13)."""
        raise NotImplementedError(f"MCP-13: {_ISSUE}")

    async def get(self, caller: str, task_id: str) -> TaskRecord:
        """The caller's task.

        Raises:
            TaskNotFound: no such task, or it is another caller's.
        """
        raise NotImplementedError(f"MCP-18: {_ISSUE}")

    async def wait(
        self, caller: str, task_id: str, *, after: int | None = None, timeout: float
    ) -> TaskRecord:
        """The caller's task once it is past ``after``, terminal or waiting on an
        input, or as it is after ``timeout`` seconds (STA-5)."""
        raise NotImplementedError(f"STA-5: {_ISSUE}")

    async def cancel(self, caller: str, task_id: str) -> TaskRecord:
        """Cancels the caller's task from any replica (STA-13).

        Raises:
            TaskNotFound: as ``get``.
            TaskNotCancelable: it is already terminal.
        """
        raise NotImplementedError(f"STA-13: {_ISSUE}")

    async def list_tasks(self, caller: str, query: TaskQuery) -> TaskPage:
        """The caller's tasks for one agent (A2A-13)."""
        raise NotImplementedError(f"A2A-13: {_ISSUE}")

    async def stop(self) -> None:
        """Fails every turn this replica can't finish before it stops (STA-14)."""
        raise NotImplementedError(f"STA-14: {_ISSUE}")
