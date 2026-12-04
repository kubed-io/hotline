"""Tasks and contexts in kubed-mcp's ``Store``, and waiting on its ``Bus`` (STA-1 to
STA-5). The only module that knows a key or a TTL.
"""

from __future__ import annotations

from collections.abc import Callable

from kubed.mcp.bus import Bus
from kubed.mcp.store import Store

from ..config import HubSettings
from ..domain import ContextRecord, TaskPage, TaskQuery, TaskRecord

_ISSUE = "kubed-io/hotline#4"

# How many entries an index keeps (STA-1).
CALLER_INDEX_MAX = 500
CONTEXT_INDEX_MAX = 100


def task_key(task_id: str) -> str:
    return f"task:{task_id}"


def context_key(caller: str, agent: str, context_id: str) -> str:
    return f"ctx:{caller}:{agent}:{context_id}"


def caller_index_key(caller: str) -> str:
    return f"idx:caller:{caller}"


def context_index_key(caller: str, agent: str, context_id: str) -> str:
    return f"idx:ctx:{caller}:{agent}:{context_id}"


def changed_topic(task_id: str) -> str:
    """The bus topic a task write notifies (BUS-5)."""
    return f"changed:{task_key(task_id)}"


class TaskRecords:
    """Every write goes through ``Store.update`` with ``notify=True`` and raises
    ``version`` (STA-2, STA-5). No method lists keys (STA-4)."""

    def __init__(self, store: Store, bus: Bus, settings: HubSettings) -> None:
        self._store = store
        self._bus = bus
        self._settings = settings

    async def create(self, record: TaskRecord) -> TaskRecord:
        """Writes a new task, then prepends it to both indexes (STA-3)."""
        raise NotImplementedError(f"STA-1, STA-3: {_ISSUE}")

    async def get(self, task_id: str) -> TaskRecord | None:
        raise NotImplementedError(f"STA-1: {_ISSUE}")

    async def update(
        self, task_id: str, change: Callable[[TaskRecord], TaskRecord | None]
    ) -> TaskRecord | None:
        """A compare-and-set on one task. ``change`` returns the new record, or None
        to leave it as it is. It may run more than once. None when there is no task."""
        raise NotImplementedError(f"STA-2: {_ISSUE}")

    async def wait(
        self, task_id: str, *, after: int, timeout: float
    ) -> TaskRecord | None:
        """The record once its ``version`` is past ``after`` or it is terminal or
        ``input_required``; the record as it is after ``timeout`` seconds (STA-5)."""
        raise NotImplementedError(f"STA-5: {_ISSUE}")

    async def progress(self, task_id: str, text: str) -> None:
        """Sets a working task's ``status_message`` from a backend that streams."""
        raise NotImplementedError(f"STA-2: {_ISSUE}")

    async def list(self, caller: str, query: TaskQuery) -> TaskPage:
        """A caller's tasks from its index, newest first (STA-1, STA-3)."""
        raise NotImplementedError(f"STA-3: {_ISSUE}")

    async def context(
        self, caller: str, agent: str, context_id: str
    ) -> ContextRecord | None:
        raise NotImplementedError(f"STA-1: {_ISSUE}")

    async def put_context(
        self, caller: str, agent: str, context_id: str, record: ContextRecord
    ) -> None:
        raise NotImplementedError(f"STA-1: {_ISSUE}")

    async def forget_context(self, caller: str, agent: str, context_id: str) -> None:
        """Drops a conversation the backend no longer has (BCK-19)."""
        raise NotImplementedError(f"BCK-19: {_ISSUE}")
