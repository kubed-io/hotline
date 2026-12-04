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

from dataclasses import dataclass
from datetime import datetime

from kubed.mcp.bus import Bus
from kubed.mcp.store import StoreConflict

from ..backends import BackendRegistry
from ..config import HubSettings, canonical, display
from ..domain import (
    ContextBusy,
    ContextNotFound,
    ContextRecord,
    DataPart,
    DecisionRequired,
    InvalidRequest,
    Message,
    Part,
    SendRequest,
    TaskNotAcceptingInput,
    TaskNotFound,
    TaskPage,
    TaskQuery,
    TaskRecord,
    TaskState,
    TextPart,
    new_id,
    utc_now,
)
from .directory import Directory
from .records import TaskRecords
from .turns import Turns

_ISSUE = "kubed-io/hotline#6"

# Seconds a context claimed for a task that has no record yet stays busy: its sender
# is between the claim and the create. A sender that died there blocks it this long.
CLAIM_GRACE = 10.0

# How many more times ``accept`` creates a task after a ``StoreConflict``.
CREATE_RETRIES = 3

# The states that keep a conversation's latest task in the way of a new one.
_BUSY_STATES = frozenset(
    {TaskState.SUBMITTED, TaskState.WORKING, TaskState.INPUT_REQUIRED}
)


@dataclass(frozen=True)
class Accepted:
    """A request the hub took: its task, and the turn its user message starts."""

    record: TaskRecord
    turn: int


def turn_of(record: TaskRecord, message_id: str) -> int | None:
    """The turn the user message ``message_id`` starts: its 1-based place among the
    record's user messages. None when the record has no such user message."""
    users = [m.message_id for m in record.messages if m.role == "user"]
    return users.index(message_id) + 1 if message_id in users else None


def message_id_for(request_id: str | None) -> str:
    """The id of a request's user message: ``msg_`` and the hex of the request's
    carried id (``tsk_<hex>``), so a redelivered request finds its own message; a
    new id when nothing is carried."""
    if request_id is None:
        return new_id("msg")
    return "msg_" + request_id.rpartition("_")[2]


def _age(timestamp: str) -> float:
    """Seconds since ``timestamp``, an ISO-8601 UTC time as ``utc_now`` writes it."""
    now = datetime.fromisoformat(utc_now())
    return (now - datetime.fromisoformat(timestamp)).total_seconds()


def _no_input(record: TaskRecord) -> TaskNotAcceptingInput:
    return TaskNotAcceptingInput(
        f"Task '{record.task_id}' is {record.state} and takes no input. "
        f"Send with context_id='{record.context_id}' to start a new turn."
    )


def _not_pending(record: TaskRecord) -> InvalidRequest:
    pending = ", ".join(p.input_id for p in record.pending_inputs)
    return InvalidRequest(
        f"Task '{record.task_id}' has pending inputs {pending}: "
        "pass input_id, one of them."
    )


def _context_busy(context_id: str, task_id: str, state: TaskState) -> ContextBusy:
    return ContextBusy(
        f"Context '{context_id}' is busy with task '{task_id}' ({state}); "
        "poll or answer it first."
    )


class Hub:
    def __init__(
        self,
        settings: HubSettings,
        directory: Directory,
        backends: BackendRegistry,
        records: TaskRecords,
        turns: Turns,
        bus: Bus,
    ) -> None:
        self.settings = settings
        self.directory = directory
        self._backends = backends
        self._records = records
        self._turns = turns
        self._bus = bus
        # Task id to the runner key of each turn this replica runs, for ``stop``.
        self._running: dict[str, str] = {}

    def clamp_wait(self, wait_seconds: float | None) -> float:
        """``wait_seconds`` within ``[0, max_wait]``; ``default_wait`` when None
        (MCP-10)."""
        if wait_seconds is None:
            return self.settings.default_wait
        return min(max(wait_seconds, 0), self.settings.max_wait)

    async def accept(
        self, caller: str, request: SendRequest, *, task_id: str | None = None
    ) -> Accepted:
        """Validates ``request`` and records it: a new task, or an answer on one.

        ``task_id`` is the id minted before the work was deferred (STA-10). For a
        new task it is the task's id, and a record already under it is returned as
        it is. For an answer it names only the request's message, by which a
        redelivered answer finds itself.

        A new task on a conversation claims it first (``claim_context``), so of two
        senders on one conversation one is accepted and the other is ``ContextBusy``.

        Raises:
            HotlineError: one of MCP-9's refusals, by its type.
        """
        card = await self.directory.require(request.to)
        agent = canonical(request.to)
        shown = display(card.namespace, card.name)
        if not request.message and request.decision is None:
            raise InvalidRequest(
                "send_message needs a message, or a decision with task_id."
            )
        if request.decision is not None and request.task_id is None:
            raise InvalidRequest(
                "decision requires task_id for an input_required approval task."
            )
        message_id = message_id_for(task_id)
        if request.task_id is not None:
            return await self._answer(caller, agent, request, message_id)
        return await self._open(caller, agent, shown, request, message_id, task_id)

    async def _answer(
        self, caller: str, agent: str, request: SendRequest, message_id: str
    ) -> Accepted:
        """A request naming a task: the answer to one of its pending inputs."""
        task_id = request.task_id or ""
        record = await self._records.get(task_id)
        if record is None or record.caller != caller or record.agent != agent:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        turn = turn_of(record, message_id)
        if turn is not None:
            return Accepted(record, turn)
        if record.state != TaskState.INPUT_REQUIRED:
            raise _no_input(record)
        pending = [p.input_id for p in record.pending_inputs]
        if request.decision is None:
            raise DecisionRequired(
                f"Task '{task_id}' is waiting on input {', '.join(pending)}: "
                "answer it with decision."
            )
        input_id = request.input_id
        if input_id is None and len(pending) == 1:
            input_id = pending[0]
        if input_id is None or input_id not in pending:
            raise _not_pending(record)
        parts: list[Part] = [
            DataPart(data={"input_id": input_id, "decision": request.decision})
        ]
        if request.message:
            parts.append(TextPart(text=request.message))
        answer = Message(
            message_id=message_id, role="user", parts=parts, created_at=utc_now()
        )

        def take(old: TaskRecord) -> TaskRecord | None:
            if turn_of(old, message_id) is not None:
                return None  # the same answer, redelivered, got here first
            if old.state != TaskState.INPUT_REQUIRED:
                return None
            if input_id not in {p.input_id for p in old.pending_inputs}:
                return None  # answered, or replaced, since it was read
            return old.model_copy(
                update={
                    "state": TaskState.WORKING,
                    "status_message": None,
                    "messages": [*old.messages, answer],
                }
            )

        updated = await self._records.update(task_id, take)
        if updated is None:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        turn = turn_of(updated, message_id)
        if turn is None and updated.state == TaskState.INPUT_REQUIRED:
            raise _not_pending(updated)
        if turn is None:
            raise _no_input(updated)
        return Accepted(updated, turn)

    async def _open(
        self,
        caller: str,
        agent: str,
        shown: str,
        request: SendRequest,
        message_id: str,
        task_id: str | None,
    ) -> Accepted:
        """A request naming no task: a new task, on a new or a given conversation."""
        if task_id is not None:
            found = await self._records.get(task_id)
            if found is not None:
                if found.caller != caller or found.agent != agent:
                    raise TaskNotFound(f"Task '{task_id}' not found.")
                return Accepted(found, 1)
        new = task_id or new_id("tsk")
        context_id = request.context_id or new_id("ctx")
        ctx: ContextRecord | None = None
        if request.context_id is not None:
            ctx = await self._free_context(caller, agent, shown, context_id, own=new)
        claimed = await self._records.claim_context(
            caller,
            agent,
            context_id,
            task_id=new,
            expected=None if ctx is None else ctx.latest_task_id,
        )
        if not claimed:
            # Another sender moved the conversation on since it was read: refuse as
            # a moment later, or name the claim whose task isn't created yet.
            again = await self._free_context(caller, agent, shown, context_id, own=new)
            raise _context_busy(context_id, again.latest_task_id, TaskState.SUBMITTED)
        now = utc_now()
        record = TaskRecord(
            task_id=new,
            context_id=context_id,
            agent=agent,
            caller=caller,
            state=TaskState.SUBMITTED,
            turn=0,
            messages=[
                Message(
                    message_id=message_id,
                    role="user",
                    parts=[TextPart(text=request.message or "")],
                    created_at=now,
                )
            ],
            backend_state=(
                {"cursor": ctx.backend_cursor}
                if ctx is not None and ctx.backend_cursor is not None
                else {}
            ),
            created_at=now,
            updated_at=now,
        )
        retries = 0
        while True:
            try:
                return Accepted(await self._records.create(record), 1)
            except StoreConflict:
                retries += 1
                if retries > CREATE_RETRIES:
                    raise

    async def _free_context(
        self, caller: str, agent: str, shown: str, context_id: str, *, own: str
    ) -> ContextRecord:
        """The conversation ``context_id``, when a new task ``own`` may join it.

        Raises:
            ContextNotFound: there is no such conversation.
            ContextBusy: its latest task is in the way (``_busy``).
        """
        ctx = await self._records.context(caller, agent, context_id)
        if ctx is None:
            raise ContextNotFound(
                f"Context '{context_id}' not found for agent '{shown}'; "
                "omit context_id to start a new conversation."
            )
        busy = await self._busy(ctx, own=own)
        if busy is not None:
            raise _context_busy(context_id, *busy)
        return ctx

    async def _busy(
        self, ctx: ContextRecord, *, own: str
    ) -> tuple[str, TaskState] | None:
        """The task that keeps the conversation busy, with its state, or None.

        That is its latest task while it is submitted, working or waiting on an
        input; or, for a latest task with no record, a claim younger than
        ``CLAIM_GRACE``, whose sender is still creating it. ``own``, the task being
        accepted, is never in its own way.
        """
        if ctx.latest_task_id == own:
            return None
        latest = await self._records.get(ctx.latest_task_id)
        if latest is not None:
            if latest.state in _BUSY_STATES:
                return latest.task_id, latest.state
            return None
        if _age(ctx.updated_at) < CLAIM_GRACE:
            return ctx.latest_task_id, TaskState.SUBMITTED
        return None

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
        """The caller's task (MCP-18).

        Raises:
            TaskNotFound: no such task, or it is another caller's.
        """
        record = await self._records.get(task_id)
        if record is None or record.caller != caller:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        return record

    async def wait(
        self, caller: str, task_id: str, *, after: int | None = None, timeout: float
    ) -> TaskRecord:
        """The caller's task once it is past ``after`` (its version now when None),
        terminal or waiting on an input, or as it is after ``timeout`` seconds
        (STA-5).

        Raises:
            TaskNotFound: as ``get``, or it expired while waited on.
        """
        record = await self.get(caller, task_id)
        woken = await self._records.wait(
            task_id,
            after=record.version if after is None else after,
            timeout=timeout,
        )
        if woken is None:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        return woken

    async def cancel(self, caller: str, task_id: str) -> TaskRecord:
        """Cancels the caller's task from any replica (STA-13).

        Raises:
            TaskNotFound: as ``get``.
            TaskNotCancelable: it is already terminal.
        """
        raise NotImplementedError(f"STA-13: {_ISSUE}")

    async def list_tasks(self, caller: str, query: TaskQuery) -> TaskPage:
        """The caller's tasks for one agent (A2A-13)."""
        return await self._records.list(caller, query)

    async def stop(self) -> None:
        """Fails every turn this replica can't finish before it stops (STA-14)."""
        raise NotImplementedError(f"STA-14: {_ISSUE}")
