"""The hub: the one service every front door calls.

MCP tools, A2A methods and HTTP routes each translate their own wire into a
``SendRequest`` or a task id, call a method here, and translate the ``TaskRecord``
that comes back. The rules about who may send what to which task (MCP-9) are written
here and nowhere else. A refusal is a ``domain.HotlineError``.

How a message becomes a task result::

    accept()   validate, then create the task or take the answer        any replica
    start()    queue the turn on Docket                                 any replica
    run_turn() claim the task, call the backend, store the result       a worker
    wait()     return when the task changes                             any replica

``send`` is accept, start and wait: what a plain call does (path B, MCP-13). An MCP
task runs accept and ``run_turn`` inside its own execution and never waits on a
second queued task (path A, STA-7).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import traceback
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any

import anyio
from kubed.mcp.bus import Bus
from kubed.mcp.store import StoreConflict, StoreUnavailable

from ..backends import (
    NO_CREDENTIAL,
    Answer,
    Backend,
    BackendRegistry,
    JobEvent,
    Line,
    NoCredential,
    Progress,
    TurnResult,
    UnknownInputError,
    webhooks,
)
from ..backends.sanitize import redact, redact_data, secrets_of
from ..config import HubSettings, address, canonical, display
from ..domain import (
    EVERY,
    TERMINAL_STATES,
    ContextNotFound,
    ContextRecord,
    DataPart,
    Delivery,
    EventsOff,
    Given,
    InvalidRequest,
    Message,
    Part,
    PendingInput,
    Person,
    RefuseRequest,
    Selection,
    SendRequest,
    TaskNotAcceptingInput,
    TaskNotCancelable,
    TaskNotFound,
    TaskPage,
    TaskQuery,
    TaskRecord,
    TaskState,
    TaskTerminal,
    TextPart,
    UnknownAgent,
    WatchStopped,
    new_id,
    utc_now,
)
from ..domain.identity import ADMIN_SUBJECT, parts, plain, shown_name
from ..domain.tenant import SLUG
from . import cleanup, jobs
from .directory import Directory
from .inboxes import Inboxes
from .inputs import InputTimers
from .jobs import Jobs
from .mail import Mail
from .notifications import Notifications
from .records import (
    SETTLED,
    TaskRecords,
    cancel_topic,
    finished,
    is_key_safe,
    own_end,
    pending_at,
)
from .turns import Turns

if TYPE_CHECKING:
    from ..caller import Caller

log = logging.getLogger(__name__)

# How many more times ``accept`` creates a task after a ``StoreConflict``, and how
# many times a send claims its conversation again after losing (MAIL-32).
CREATE_RETRIES = 3
HOLD_EVERY = 60.0  # how long ``hold`` waits on the bus before it looks again
# A send waiting for mail is polled again after this share of the time it has waited,
# so an answer is read late by at most that share, and by at most this many seconds
# (MCP-44).
MAIL_POLL_SHARE = 1 / 4
MAIL_POLL_MAX = 30.0

# The states of a mail task nobody has answered, taken or not.
_UNANSWERED = frozenset({TaskState.SUBMITTED, TaskState.WORKING})

INTERRUPTED = "interrupted by a restart; send again"
NOT_PENDING = "that input is no longer pending; send again"
CANCELLED_BY_CALLER = "cancelled by the caller"
SERVER_STOPPED = "the server stopped; send again"
NOT_QUEUED = "the turn couldn't be queued; send again"
# A task behind its queue's head (STA-17); the claim of its turn clears it.
WAITING = "waiting for the tasks before it in this conversation"
NOT_POSTED = "the mail couldn't be posted; send again"
NO_INPUT_ANSWER = "no answer to its input in time; send again"
# A pending task's status while its job runs on (BCK-32).
BACKGROUND = "the agent is working in the background"
# A pending task's job outlived the agent's ``job_timeout`` (BCK-34).
JOB_LATE = "the agent did not finish within {seconds} s"
# A pending task whose agent left the config: a turn's text for the same KeyError.
AGENT_GONE = "the agent's backend failed (KeyError)"
NOT_LISTED = "the agent is no longer listed"

# The refusal of an event to a backend that takes none (BCK-35): it names nothing.
EVENTS_OFF = "no such backend takes events"

# What a cleanup's warning says was left undone.
UNFREED = "its claimed conversation wasn't freed"
UNPENDED = "its pending result wasn't written"
UNFORGOTTEN = "an event's delivery note wasn't forgotten"

# The runner key of a turn an MCP task runs inline (path A): this and the carried id.
# Its cancel reaches it over the bus, on ``cancel_topic`` (Branch 2).
MCP_RUNNER = "mcp:"


@dataclass(frozen=True)
class Accepted:
    """A request the hub took: its task, and the turn its user message starts.
    ``waits`` says the task stands behind its queue's head: its turn is not queued
    until the head's leave or its fallback starts it (STA-18). ``answered`` says the
    request answered the mail task ``record`` (MAIL-33), a redelivered answer too, as
    a door tells its caller (MCP-11). ``covered`` are the other tasks the answer
    settled, and ``uncovered`` those it named and couldn't (MAIL-44)."""

    record: TaskRecord
    turn: int
    waits: bool = False
    answered: bool = False
    covered: tuple[str, ...] = ()
    uncovered: tuple[str, ...] = ()

    @property
    def mail(self) -> bool:
        """The task is mail to an inbox: it runs no turn (MAIL-23)."""
        return self.record.box is not None


def turn_of(record: TaskRecord, message_id: str) -> int | None:
    """The turn the user message ``message_id`` starts: its 1-based place among the
    record's user messages. None when the record has no such user message."""
    users = [m.message_id for m in record.messages if m.role == "user"]
    return users.index(message_id) + 1 if message_id in users else None


def returned_turn(record: TaskRecord) -> int:
    """The turn a door returns ``record`` at (MAIL-34): its own, or, for a configured
    agent's task an answer moved to ``working`` before a worker claimed the answer's
    turn, that turn: the place of its latest user message (``turn_of``). Mail runs
    no turn, and a ``submitted`` task's next turn is ``covers``'."""
    users = sum(1 for m in record.messages if m.role == "user")
    if record.state == TaskState.WORKING and record.box is None and users > record.turn:
        return users
    return record.turn


def _answered_with(record: TaskRecord, message_id: str) -> bool:
    """Whether ``record`` holds the agent message ``message_id``: an answer made."""
    return any(
        m.message_id == message_id and m.role == "agent" for m in record.messages
    )


def message_id_for(request_id: str | None) -> str:
    """The id of a request's user message: ``msg_`` and the hex of the request's
    carried id (``tsk_<hex>``), so a redelivered request finds its own message; a
    new id when nothing is carried."""
    if request_id is None:
        return new_id("msg")
    return "msg_" + request_id.rpartition("_")[2]


NO_MESSAGE = "{send} needs a message, or {inputs} with {task_id}."
INPUTS_NEED_TASK = "{inputs} requires {task_id}: it answers a task's pending inputs."
NO_INPUT = (
    "Task '{task}' is {state} and takes no input. "
    "Send your message now with {context} and without {task_id}: "
    "it becomes a task of its own in this conversation."
)
# An answer by task_id to a mail task already answered, or ended (MCP-9).
ANSWERED = "Task '{task}' is {state} and takes no answer."
# A refusal of a mail task that has ended (MAIL-35).
REFUSED = "Task '{task}' is {state} and can't be refused."
# A send with no task_id to a sender with several open tasks, whom the lookup
# refuses: a new message could only be an unknown agent (MAIL-33).
SEVERAL_OPEN = (
    "Several messages from '{agent}' wait for your answer: {ids}. "
    "Answer one with {task_id}=<its id>."
)
# A flag a configured agent has no use for (MAIL-43).
ALWAYS_ANSWERS = "Agent '{agent}' always answers: {needs_answer}=false is for an inbox."
# An answer that would cover other tasks, refused whole (MAIL-44): it answers no mail,
# or it names what is no open mail of the caller's from the same sender.
COVERS_NOTHING = (
    "{also_answers} goes with {task_id}, a message in your inbox that you answer."
)
NOT_OPEN = "Not open messages to you from '{agent}': {ids}. Nothing was answered."
# The status of a mail task another task's answer covers (MAIL-44).
ANSWERED_IN = "answered in task '{task}'"
# MCP-35's refusals: a key that isn't pending, a value its input doesn't take.
NOT_THOSE_INPUTS = (
    "Task '{task}' has pending inputs {pending}: pass {inputs} with those keys."
)
BAD_INPUT_VALUE = "Input '{input}' takes {takes}."
NO_CONTEXT = (
    "Context '{context}' not found for agent '{agent}'; "
    "omit {context_id} to start a new conversation."
)
# The same, for a conversation that the agent started with the caller (MCP-9).
THEIR_CONTEXT = (
    "Context '{context}' belongs to '{agent}', who wrote to you in it; "
    "omit {context_id}: a new message needs none."
)


def _is_open(record: TaskRecord | None, asker: str, caller: str) -> bool:
    """Whether ``record`` is mail from ``asker`` to ``caller``, identities, that
    nobody has answered: what an answer settles, itself or with another."""
    return (
        record is not None
        and record.box is not None
        and canonical(record.caller) == canonical(asker)
        and canonical(record.agent) == canonical(caller)
        and record.state in _UNANSWERED
    )


def _no_input(record: TaskRecord) -> TaskNotAcceptingInput:
    refusal = TaskTerminal if record.state in TERMINAL_STATES else TaskNotAcceptingInput
    return refusal.worded(
        NO_INPUT,
        task=record.task_id,
        state=f"{record.state}",
        context=Given("context_id", record.context_id),
    )


def _not_those(record: TaskRecord) -> InvalidRequest:
    pending = ", ".join(p.input_id for p in record.pending_inputs)
    return InvalidRequest.worded(NOT_THOSE_INPUTS, task=record.task_id, pending=pending)


def _bad_value(pending: PendingInput) -> InvalidRequest:
    if pending.kind == "approval":
        takes = "true or false"
    elif pending.options:
        takes = "one of " + ", ".join(f"'{option}'" for option in pending.options)
    else:
        takes = "text"
    return InvalidRequest.worded(BAD_INPUT_VALUE, input=pending.input_id, takes=takes)


def _fits(pending: PendingInput, value: Answer) -> bool:
    """``value`` is one ``pending.value_schema()`` takes: a bool for an approval,
    one of the options for a choice, non-empty text for an open question."""
    if pending.kind == "approval":
        return isinstance(value, bool)
    if not isinstance(value, str):
        return False
    return value in pending.options if pending.options else value != ""


def _answers(record: TaskRecord, request: SendRequest) -> dict[str, Answer]:
    """What ``request`` answers on ``record``, a task in ``input_required``, by
    MCP-35's rule. With ``inputs``, every key must be pending and every value must
    fit; an input left out stays pending. Without, a reply accepts every pending
    input: an approval is ``true``, a question the ``message``.

    Raises:
        InvalidRequest: ``NOT_THOSE_INPUTS`` or ``BAD_INPUT_VALUE``.
    """
    pending = {p.input_id: p for p in record.pending_inputs}
    if request.inputs is not None:
        if not request.inputs or any(key not in pending for key in request.inputs):
            raise _not_those(record)
        for key, value in request.inputs.items():
            if not _fits(pending[key], value):
                raise _bad_value(pending[key])
        return dict(request.inputs)
    text = request.message or ""
    answers: dict[str, Answer] = {}
    for p in record.pending_inputs:
        value: Answer = True if p.kind == "approval" else text
        if not _fits(p, value):
            raise _bad_value(p)
        answers[p.input_id] = value
    return answers


def _json_object(body: bytes) -> dict[str, Any] | None:
    """``body`` as a JSON object, or None when it is not one."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _secrets_of(line: Line) -> list[str]:
    """What a text about this agent must not show: the resolved config's secrets
    and its entry's (a ``params`` value given as a reference, as the registry read
    it once: the value in the URL). It never raises: a token reference that finds
    nothing is skipped (``secrets_of``)."""
    return secrets_of(line.agent) + secrets_of(line.entry)


def _redacted(result: TurnResult, secrets: list[str]) -> TurnResult:
    """``result`` with URL userinfo and the agent's secrets taken out of what a caller
    reads of it (BCK-15): its status, the agent's message, as its streamed text is,
    each pending input's prompt and metadata, where a gated tool call's arguments are
    shown, and its artifacts, a tool item's arguments and output among them. An
    input's id and options are kept: an answer names them."""
    status, message = result.status_message, result.message
    return result.model_copy(
        update={
            "status_message": None if status is None else redact(status, secrets),
            "message": None
            if message is None
            else message.model_copy(
                update={"parts": [_redacted_part(p, secrets) for p in message.parts]}
            ),
            "pending_inputs": [
                p.model_copy(
                    update={
                        "prompt": redact(p.prompt, secrets),
                        "metadata": redact_data(p.metadata, secrets),
                    }
                )
                for p in result.pending_inputs
            ],
            "artifacts": [
                a.model_copy(
                    update={
                        "name": None if a.name is None else redact(a.name, secrets),
                        "parts": [_redacted_part(part, secrets) for part in a.parts],
                        "metadata": redact_data(a.metadata, secrets),
                    }
                )
                for a in result.artifacts
            ],
        }
    )


def _redacted_part(part: Part, secrets: list[str]) -> Part:
    if isinstance(part, TextPart):
        return part.model_copy(update={"text": redact(part.text, secrets)})
    return part.model_copy(update={"data": redact_data(part.data, secrets)})


def _log_failure(
    level: int,
    task_id: str,
    what: str,
    exc: BaseException,
    secrets: Iterable[str] = (),
) -> None:
    """Logs ``exc`` with its traceback, redacted: an exception's text may carry a
    credential, and none is ever logged (BCK-15)."""
    trace = redact("".join(traceback.format_exception(exc)), secrets)
    log.log(level, "task %s: %s\n%s", task_id, what, trace.rstrip("\n"))


def _holds(record: TaskRecord, runner: str) -> bool:
    """The task is working under ``runner``: only then may that runner write it."""
    return record.state == TaskState.WORKING and record.runner_key == runner


def _released(record: TaskRecord, runner: str) -> TaskRecord | None:
    """A task that ended under ``runner``, by a cancel, with ``runner``'s key
    cleared; None when there is nothing to clear. The runner clears its own key."""
    if record.state in TERMINAL_STATES and record.runner_key == runner:
        return record.model_copy(update={"runner_key": None})
    return None


def _waits_on(record: TaskRecord, turn: int, job: str | None) -> bool:
    """The task is pending at ``turn`` on ``job``: ``working`` there, waiting on it
    (BCK-32). Only then may a check's result or the job limit end it."""
    return (
        job is not None
        and record.state == TaskState.WORKING
        and record.turn == turn
        and record.job == job
    )


def _unsent(old: TaskRecord, message_id: str, runner: str | None) -> bool:
    """The task's turn never ran, and the request whose user message is
    ``message_id`` may end it: it is submitted or working, unclaimed or under
    ``runner``, its latest user message is ``message_id`` (a turn another request
    started is never ended), and that message's turn isn't marked sent (a sent turn's
    outcome is unknown: it stays STA-11's, or the caller's cancel). A pending task
    (BCK-32) passes, as its write drops the mark: the write that ends it queues its
    job's cancel (``unjob:``, BCK-16)."""
    users = [m.message_id for m in old.messages if m.role == "user"]
    return (
        old.state in (TaskState.SUBMITTED, TaskState.WORKING)
        and old.runner_key in (None, runner)
        and users[-1:] == [message_id]
        and old.backend_state.get("sent_turn") != turn_of(old, message_id)
    )


def _turn_input(
    record: TaskRecord, number: int
) -> tuple[str, dict[str, Answer] | None]:
    """User message number ``number``'s text, and its ``inputs`` when it is an
    answer (MCP-35)."""
    message = [m for m in record.messages if m.role == "user"][number - 1]
    text = "\n".join(p.text for p in message.parts if isinstance(p, TextPart))
    inputs = next(
        (
            p.data["inputs"]
            for p in message.parts
            if isinstance(p, DataPart)
            and isinstance(p.data, dict)
            and isinstance(p.data.get("inputs"), dict)
        ),
        None,
    )
    return text, inputs


def _raise_lost_cancel() -> None:
    """Raises the cancel the running task was asked for and never got (MCP-44): on
    3.11, redis-py's ``asyncio.wait_for`` can return a finished read and drop the
    ``CancelledError`` without ``uncancel()``, so ``cancelling()`` stays raised. A
    cancel taken back (an anyio scope's, an ``asyncio.timeout``'s) counts no more."""
    task = asyncio.current_task()
    if task is not None and task.cancelling():
        raise asyncio.CancelledError()


class Hub:
    def __init__(
        self,
        settings: HubSettings,
        directory: Directory,
        backends: BackendRegistry,
        records: TaskRecords,
        turns: Turns,
        bus: Bus,
        mail: Mail,
        inputs: InputTimers,
        notifications: Notifications,
        inboxes: Inboxes,
        jobs: Jobs,
    ) -> None:
        self.settings = settings
        self.directory = directory
        self._backends = backends
        self._records = records
        self._turns = turns
        self._bus = bus
        self._mail = mail
        self._inputs = inputs
        self._notifications = notifications
        self._inboxes = inboxes
        self._jobs = jobs
        # The backend exchanges this replica runs at once (CFG-6, STA-12).
        self._slots = anyio.Semaphore(settings.max_running_turns)
        # ``(tenant, task_id)`` to the runner key of each turn this replica runs, for
        # ``stop``: a task id alone is one task only inside its tenant.
        self._running: dict[tuple[str, str], str] = {}
        # Set by ``stop``: a turn ended from now on fails with STA-14's reason.
        self._stopping = False
        # Each task wait in progress here (``_watched``), which ``stop`` ends.
        self._watches: set[anyio.CancelScope] = set()

    def clamp_wait(self, wait_seconds: float | None) -> float:
        """``wait_seconds`` within ``[0, max_wait]``; ``default_wait`` when None
        (MCP-10)."""
        if wait_seconds is None:
            return self.settings.default_wait
        return min(max(wait_seconds, 0), self.settings.max_wait)

    async def accept(
        self,
        tenant: str,
        caller: str,
        request: SendRequest,
        *,
        task_id: str | None = None,
        scope: Selection = EVERY,
        queued: bool = False,
        sender: Person | None = None,
    ) -> Accepted:
        """Validates ``request`` and records it: a new task, or an answer on one.

        ``sender`` is who signed in to send it (``caller.sender_of``): a new task
        records it, and an answer changes no task's (DOM-8).

        ``task_id`` is the id minted before the work was deferred (STA-10). For a
        new task it is the task's id, and a record already under it is returned as
        it is. For an answer it names only the request's message, by which a
        redelivered answer finds itself.

        ``scope`` is the session's ``Hotline-Agents`` selection (MCP-24): an agent
        outside it is unknown, and so is an answer to its task's pending inputs; an
        answer to mail passes it (MAIL-33).

        An agent whose ``accepts`` leave the caller's address out (TNT-13) is refused
        as if it were not there, before anything else of the request is read; an
        answer (below) still lands.

        ``queued`` says the caller will queue the turn on Docket (``send``, path B):
        a send that is no answer is then refused with ``NoScheduler`` before anything
        is written, where there is no Docket (outside a serving app). Mail
        needs Docket for its expiry whoever calls, and is refused the same way at its
        arm. An answer needs none.

        A new task on a conversation claims it first (``claim_context``). No send makes
        its conversation busy (MAIL-32): a claim another sender beat is read and made
        again, so two senders racing on one conversation are both accepted.

        A new task for an inbox is mail (MAIL-23): the ``expire:`` timer is armed
        first (``Mail.arm``), then the task is recorded, then its message is posted
        in the box of its address (``Mail.post``), so a crash at any point is ended by
        the expiry. It runs no turn: its reader answers it by sending a message.

        Every send to an inbox is a task of its own (MAIL-32): one already open from
        the same sender stays open. The order for mail: the new task's expiry is
        armed (a Docket that fails there has written nothing); the task is created,
        which puts it on the open list of its pair (``open_tasks``); its message is
        posted. A send refused before the create leaves no task, and its expiry is
        disarmed; a post that fails fails the task (``_post``).

        A send whose ``task_id`` names a mail task the caller received from ``to``
        answers that task, first of all (``_answer_mail``, MAIL-33): it needs no card,
        so it passes the asker's accept list and the session's selection, and no
        Docket. One already answered, or ended, is ``TaskTerminal``.

        A send without ``task_id`` answers only a ``to`` the lookup refuses
        (``_answered``, MAIL-33): the one open mail task from it is completed and
        returned (``_complete``), and several open are refused. To any other ``to`` it
        is a new message, even beside one open from it. An answer's redelivery (the
        same ``task_id``) finds the same task for as long as the answered record
        lives, ``hub.task_ttl`` (``records.answered``), however late Docket
        redelivers.

        An answer by ``task_id`` settles the tasks of ``also_answers`` with its own
        (``_answer_mail``, MAIL-44); on any other request they are refused, before
        its ``to`` is looked up. Mail that needs no answer (MAIL-43) is refused for a
        configured agent.

        Raises:
            HotlineError: one of MCP-9's refusals, by its type.
        """
        message_id = message_id_for(task_id)
        answered = await self._answer_mail(tenant, caller, request, message_id)
        if answered is not None:
            return answered
        if request.also_answers:
            raise InvalidRequest.worded(COVERS_NOTHING)
        # A send to a `to` the lookup refuses may answer the one open mail task from
        # it (MAIL-33): its sender needn't be an agent at all. Any other `to` takes a
        # new message.
        answers = (
            request.task_id is None and request.inputs is None and bool(request.message)
        )
        try:
            card = await self.directory.require(
                tenant, request.to, scope=scope, caller=caller
            )
        except UnknownAgent:
            asker = await self._asker(tenant, request.to, caller) if answers else None
            if asker is not None:
                answered = await self._answered(
                    tenant, caller, asker, request.message or "", message_id
                )
                if answered is not None:
                    return answered
            raise
        # An inbox's address is the identity ``to`` resolved to (MAIL-25).
        agent = card.inbox or canonical(request.to)
        shown = display(card.namespace, card.name)
        if not request.message and request.inputs is None:
            raise InvalidRequest.worded(NO_MESSAGE)
        if not request.needs_answer and card.kind != "inbox":
            raise InvalidRequest.worded(ALWAYS_ANSWERS, agent=shown)
        if request.inputs is not None and request.task_id is None:
            raise InvalidRequest.worded(INPUTS_NEED_TASK)
        if queued:
            await self._turns.ready()
        if request.task_id is not None:
            return await self._answer(tenant, caller, agent, request, message_id)
        if card.kind != "inbox":
            opened, _ = await self._open(
                tenant,
                caller,
                agent,
                shown,
                request,
                message_id,
                task_id,
                sender=sender,
            )
            return opened
        # The box is the address (MAIL-23).
        box = agent
        new = task_id or new_id("tsk")
        # The expiry first, so every later crash is ended by it (MAIL-27), and a send
        # refused for it destroys nothing.
        await self._mail.arm(tenant, new, box)
        try:
            opened, fresh = await self._open(
                tenant,
                caller,
                agent,
                shown,
                request,
                message_id,
                new,
                box,
                sender=sender,
            )
        except BaseException:
            with cleanup.shielded("an unused expiry wasn't cleaned up", new):
                # A cleanup that fails must not replace what is propagating (a
                # cancellation, above all): log it and let the original go on.
                try:
                    if await self._records.get(tenant, new) is None:
                        await self._mail.disarm(tenant, new)
                except Exception as exc:  # noqa: BLE001 - the original is raised
                    log.warning(
                        "task %s: an unused expiry wasn't cleaned up (%s)",
                        new,
                        type(exc).__name__,
                    )
            raise
        if fresh:
            await self._post(opened.record, message_id)
        return opened

    async def _post(self, record: TaskRecord, message_id: str) -> None:
        """Puts a new mail task's message in its box (``Mail.post``). A failure
        fails the task, as ``_unqueued`` does for a turn, and is raised: nothing
        else would end a task that holds its conversation. Once it is there, its
        box's notification series hears of it (``Notifications.landed``), which never
        raises."""
        try:
            await self._mail.post(record)
        except Exception:
            await self._end_unrun(
                record.tenant,
                record.task_id,
                message_id,
                {"state": TaskState.FAILED, "status_message": NOT_POSTED},
                "it wasn't failed unposted",
            )
            raise
        await self._notifications.landed(record)

    async def _answer_mail(
        self, tenant: str, caller: str, request: SendRequest, message_id: str
    ) -> Accepted | None:
        """The answer by ``task_id`` (MAIL-33, MCP-9): ``request`` names, with a
        message and no inputs, a mail task ``caller`` received from ``request.to``.
        That task is completed with the message (``_complete``), or returned as it is
        when this is the same answer delivered again. None for any other request, and
        for a ``task_id`` that names no such task, which goes on as before; one no key
        can hold is never asked for.

        ``also_answers`` are checked first, each against the store, and one that is no
        open mail of ``caller``'s from the same asker refuses the request with nothing
        written (MAIL-44). Then the task is completed, and only once it is are they
        (``_cover``), so an answer that loses covers nothing.

        Raises:
            TaskTerminal: the task was answered by another message, or has ended.
            InvalidRequest: ``NOT_OPEN``, naming each such id of ``also_answers``.
        """
        task_id = request.task_id
        if task_id is None or request.inputs is not None or not request.message:
            return None
        if not is_key_safe(task_id):
            return None
        record = await self._records.get(tenant, task_id)
        if (
            record is None
            or record.box is None
            or canonical(record.agent) != canonical(caller)
            or not await self._names_asker(tenant, request.to, record.caller, caller)
        ):
            return None
        # Each once, in the order given, without the task itself.
        others = [i for i in dict.fromkeys(request.also_answers) if i != task_id]
        if record.state in _UNANSWERED:
            await self._check_open(tenant, others, record.caller, caller)
            done = await self._complete(
                tenant, task_id, record.caller, caller, request.message, message_id
            )
            if done is not None:
                return await self._covering(done, others)
            # Another write won: a racing answer, a cancel, an expiry, or this same
            # answer delivered twice at once.
            record = await self._records.get(tenant, task_id)
            if record is None:
                return None
        if _answered_with(record, message_id) or (
            await self._records.answered(tenant, message_id) == task_id
        ):
            # A redelivery of an answer: it covers what the first left.
            return await self._covering(record, others)
        raise TaskTerminal.worded(ANSWERED, task=task_id, state=f"{record.state}")

    async def _check_open(
        self, tenant: str, others: list[str], asker: str, caller: str
    ) -> None:
        """Every one of ``others`` is open mail from ``asker`` to ``caller``
        (MAIL-44). The refusal says no more of an id than that it isn't.

        Raises:
            InvalidRequest: ``NOT_OPEN``, naming each that is not.
        """
        bad = [
            i
            for i in others
            if not is_key_safe(i)
            or not _is_open(await self._records.get(tenant, i), asker, caller)
        ]
        if bad:
            shown = await self.shown(tenant, asker)
            ids = ", ".join(f"'{i}'" for i in bad)
            raise InvalidRequest.worded(NOT_OPEN, agent=shown[asker], ids=ids)

    async def _covering(self, answer: TaskRecord, others: list[str]) -> Accepted:
        """The accepted answer of the mail task ``answer``, with ``others`` settled by
        it (MAIL-44). The answer stands whatever becomes of them: shielded, so a call
        cut here still settles them, and one that fails is logged by type. One that
        ended since ``_check_open``, or failed, is ``uncovered``."""
        covered: list[str] = []
        if others:
            what = "its answer didn't settle every task it covers"
            with cleanup.shielded(what, answer.task_id):
                for other in others:
                    if await self._cover(answer, other):
                        covered.append(other)
        return Accepted(
            answer,
            1,
            answered=True,
            covered=tuple(covered),
            uncovered=tuple(i for i in others if i not in covered),
        )

    async def _cover(self, answer: TaskRecord, task_id: str) -> bool:
        """Completes the mail task ``task_id``, while it is open mail of the pair of
        ``answer``, as answered in that task (MAIL-44): by compare-and-set, its status
        naming it, with no message of its own. True when it is, this call's or an
        earlier delivery's."""
        status = ANSWERED_IN.format(task=answer.task_id)
        settled = False

        def settle(old: TaskRecord) -> TaskRecord | None:
            nonlocal settled
            settled = _is_open(old, answer.caller, answer.agent)
            if not settled:
                settled = (old.state, old.status_message) == (
                    TaskState.COMPLETED,
                    status,
                )
                return None
            return finished(old, TurnResult(state=TaskState.COMPLETED), status)

        try:
            await self._records.update(answer.tenant, task_id, settle)
        except Exception as exc:  # noqa: BLE001 - the answer was written
            log.warning(
                "task %s: it wasn't settled by another's answer (%s)",
                task_id,
                type(exc).__name__,
            )
            return False
        if settled:
            await self._mail.disarm(answer.tenant, task_id)
        return settled

    async def _names_asker(self, tenant: str, to: str, asker: str, caller: str) -> bool:
        """Whether ``to`` names the asker ``asker`` of a mail task (MAIL-33): a plain
        ``to`` that is its name, or one that resolves to it (MAIL-25), so a
        ``task_id`` given out before the asker's name was shared still works
        (MAIL-24)."""
        if "@" not in to:
            return canonical(to) == plain(asker)
        try:
            return await self.directory.resolve(tenant, to, caller=caller) == asker
        except UnknownAgent:
            return False

    async def _asker(self, tenant: str, to: str, caller: str) -> str | None:
        """The identity ``to`` resolves to (MAIL-25), or None when it names none."""
        try:
            return await self.directory.resolve(tenant, to, caller=caller)
        except UnknownAgent:
            return None

    async def _answered(
        self,
        tenant: str,
        caller: str,
        asker: str,
        text: str,
        message_id: str,
    ) -> Accepted | None:
        """The one open mail task from ``asker`` (the identity a ``to`` the lookup
        refused resolved to) to ``caller``, completed with ``text`` as its answer, or
        None when there is none (MAIL-33). Several open are ``InvalidRequest`` naming
        their ids, oldest first: a new message could only be an unknown agent. Of two
        answers one wins and the other finds nothing open (``_complete``). Nothing is
        posted and no task is made. Only mail is ever answered: a backend's task is
        left as it is."""
        done = await self._records.answered(tenant, message_id)
        if done is not None and is_key_safe(done):
            again = await self._records.get(tenant, done)
            if again is not None and canonical(again.caller) == canonical(asker):
                return Accepted(again, 1, answered=True)  # a redelivery of an answer
        open_ = await self._records.open_tasks(tenant, asker, caller)
        if len(open_) > 1:
            shown = await self.shown(tenant, asker)
            raise InvalidRequest.worded(
                SEVERAL_OPEN,
                agent=shown[asker],
                ids=", ".join(r.task_id for r in open_),
            )
        if len(open_) != 1:
            return None
        record = await self._complete(
            tenant, open_[0].task_id, asker, caller, text, message_id
        )
        return None if record is None else Accepted(record, 1, answered=True)

    async def _complete(
        self,
        tenant: str,
        task_id: str,
        asker: str,
        sender: str,
        text: str,
        message_id: str,
    ) -> TaskRecord | None:
        """Completes the mail task ``task_id`` from ``asker`` to ``sender`` with
        ``text`` as its answer, while it is submitted or working: a compare-and-set,
        so of two answers one wins. Then notes the answer for a redelivery and
        disarms the task's expiry. The completed record, or None when it wrote
        nothing."""
        if not is_key_safe(task_id):
            return None
        wrote = False

        def complete(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = _is_open(old, asker, sender)
            if not wrote:
                return None
            answer = Message(
                message_id=message_id,
                role="agent",
                parts=[TextPart(text=text)],
                created_at=utc_now(),
            )
            done = finished(
                old, TurnResult(state=TaskState.COMPLETED, message=answer), None
            )
            return done.model_copy(update={"pending_inputs": []})

        record = await self._records.update(tenant, task_id, complete)
        if record is None or not wrote:
            return None
        # The answer stands: a store that fails to note it, for a redelivery, is
        # logged and no more (``disarm`` does the same for its own).
        try:
            await self._records.remember_answer(tenant, message_id, task_id)
        except Exception as exc:  # noqa: BLE001 - the answer was written
            _log_failure(
                logging.WARNING,
                task_id,
                "its answer wasn't remembered for a redelivery",
                exc,
            )
        await self._mail.disarm(tenant, task_id)
        return record

    async def refuse(
        self,
        tenant: str,
        request: RefuseRequest,
        *,
        subject: str,
    ) -> TaskRecord:
        """Refuses the mail task ``request.task_id`` (MAIL-35) for who signed in, by
        its subject part ``subject`` (``_may_refuse``): its message leaves its box,
        taken or not, and it ends ``rejected`` with the reason as its status message,
        by compare-and-set. Its expiry is disarmed.

        The message goes first, so no take after the refusal gets it. A crash before
        the write leaves a task with no message, which ``expire:`` fails.

        Raises:
            TaskNotFound: no such task in ``tenant``, it is no mail task, or the
                caller may not refuse it, whether or not it has ended (HTTP-6).
            TaskTerminal: it has ended, or ended while this ran.
        """
        task_id = request.task_id
        if not is_key_safe(task_id):
            raise TaskNotFound(f"Task '{task_id}' not found.")
        record = await self._records.get(tenant, task_id)
        if (
            record is None
            or record.box is None
            or not self._may_refuse(record.box, subject)
        ):
            raise TaskNotFound(f"Task '{task_id}' not found.")
        if record.state not in _UNANSWERED:
            raise TaskTerminal.worded(REFUSED, task=task_id, state=f"{record.state}")
        await self._mail.withdraw(record)
        wrote = False

        def refuse(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = old.box is not None and old.state in _UNANSWERED
            if not wrote:
                return None
            return old.model_copy(
                update={
                    "state": TaskState.REJECTED,
                    "status_message": request.reason,
                    "pending_inputs": [],
                }
            )

        written = self._found(
            task_id, await self._records.update(tenant, task_id, refuse)
        )
        if not wrote:
            raise TaskTerminal.worded(REFUSED, task=task_id, state=f"{written.state}")
        await self._mail.disarm(tenant, task_id)
        return written

    def _may_refuse(self, box: str, subject: str) -> bool:
        """Who may refuse mail in ``box`` (MAIL-35, AUTH-5, AUTH-6): the admin; else
        the box's own subject, from any client; a covered name's plain box
        (MAIL-26), its listener. Judged by who signed in alone: no name."""
        if subject == ADMIN_SUBJECT:
            return True
        owner = parts(box).subject
        if owner is None:
            # One no notifier covers any more has no listener: with OIDC, only the
            # admin refuses it, and its mail still ends at ``mail.answer_timeout``.
            return self.directory.listens(box, subject)
        return owner == subject

    async def _answer(
        self,
        tenant: str,
        caller: str,
        agent: str,
        request: SendRequest,
        message_id: str,
    ) -> Accepted:
        """A request naming a task: the answer to its pending inputs (MCP-35). Every
        check is made before anything is written: a wrong key or value writes and
        sends nothing."""
        task_id = request.task_id or ""
        record = (
            await self._records.get(tenant, task_id) if is_key_safe(task_id) else None
        )
        if record is None or record.caller != caller or record.agent != agent:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        turn = turn_of(record, message_id)
        if turn is not None:
            return Accepted(record, turn)
        if record.state != TaskState.INPUT_REQUIRED:
            raise _no_input(record)
        inputs = _answers(record, request)
        parts: list[Part] = [DataPart(data={"inputs": inputs})]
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
            if not set(inputs) <= {p.input_id for p in old.pending_inputs}:
                return None  # answered, or replaced, since it was read
            return old.model_copy(
                update={
                    "state": TaskState.WORKING,
                    "status_message": None,
                    "messages": [*old.messages, answer],
                }
            )

        updated = await self._records.update(tenant, task_id, take)
        if updated is None:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        turn = turn_of(updated, message_id)
        if turn is None and updated.state == TaskState.INPUT_REQUIRED:
            raise _not_those(updated)
        if turn is None:
            raise _no_input(updated)
        return Accepted(updated, turn)

    async def _open(
        self,
        tenant: str,
        caller: str,
        agent: str,
        shown: str,
        request: SendRequest,
        message_id: str,
        task_id: str | None,
        box: str | None = None,
        *,
        sender: Person | None = None,
    ) -> tuple[Accepted, bool]:
        """A request naming no task: a new task, on a new or a given conversation.
        ``box`` is mail's inbox, its address (MAIL-23). Also says whether this call made
        the task: a redelivery finds it already made."""
        if task_id is not None:
            found = await self._records.get(tenant, task_id)
            if found is not None:
                if found.caller != caller or found.agent != agent:
                    raise TaskNotFound(f"Task '{task_id}' not found.")
                return await self._waits(Accepted(found, 1)), False
        new = task_id or new_id("tsk")
        context_id = new_id("ctx") if request.context_id is None else request.context_id
        ctx: ContextRecord | None = None
        if request.context_id is not None:
            ctx = await self._free_context(tenant, caller, agent, shown, context_id)
        queue = box is None and self._queues(agent)
        if queue:
            # Before the create, as mail's expiry: whatever fails after, the task has
            # a way to run (STA-18). A head's check later finds its turn run.
            await self._turns.recheck(tenant, new, 1)
        now = utc_now()
        record = TaskRecord(
            tenant=tenant,
            task_id=new,
            context_id=context_id,
            agent=agent,
            caller=caller,
            sender=sender,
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
            box=box,
            needs_answer=request.needs_answer,
            queue=queue,
            created_at=now,
            updated_at=now,
        )
        try:
            expected = None if ctx is None else ctx.latest_task_id
            claimed = await self._records.claim_context(
                tenant,
                caller,
                agent,
                context_id,
                task_id=new,
                expected=expected,
                mail=box is not None,
            )
            # No send makes its conversation busy (MAIL-32): a claim another sender
            # beat is read and made again, a bounded number of times.
            for _ in range(CREATE_RETRIES):
                if claimed:
                    break
                again = await self._free_context(
                    tenant, caller, agent, shown, context_id
                )
                claimed = await self._records.claim_context(
                    tenant,
                    caller,
                    agent,
                    context_id,
                    task_id=new,
                    expected=again.latest_task_id,
                    mail=box is not None,
                )
            if not claimed:
                raise StoreConflict("the conversation kept moving")
            retries = 0
            while True:
                try:
                    created = await self._records.create(record)
                    break
                except StoreConflict:
                    retries += 1
                    if retries > CREATE_RETRIES:
                        raise
        except anyio.get_cancelled_exc_class():
            with cleanup.shielded(UNFREED, record.task_id):
                await self._unclaimed(record)
            raise
        return await self._waits(Accepted(created, 1)), created.created_at == now

    async def _waits(self, a: Accepted) -> Accepted:
        """``a``, marked ``waits`` when its task is still ``submitted`` at turn 0
        behind its queue's head, and written ``WAITING`` (STA-17). Read after the
        join: a head that leaves later starts this turn itself, and one that left
        before made this task the head."""
        record = a.record
        if not (record.queue and record.state == TaskState.SUBMITTED):
            return a
        if record.turn != 0 or await self._records.is_head(record):
            return a

        def waiting(old: TaskRecord) -> TaskRecord | None:
            if old.state != TaskState.SUBMITTED or old.turn != 0:
                return None  # started since the read: its claim cleared the wait
            if old.status_message == WAITING:
                return None
            return old.model_copy(update={"status_message": WAITING})

        written = await self._records.update(record.tenant, record.task_id, waiting)
        return Accepted(written or record, a.turn, waits=True)

    async def _unclaimed(self, record: TaskRecord) -> None:
        """A send cancelled between its context claim and its create (#51): the
        claim names a task nobody will create. While the claim is still ``record``'s,
        the task is created ended (``_ended``), as a cancel a moment later leaves it,
        so the conversation's latest task is one that exists (STA-13). A claim never
        written makes nothing, and a record already there is kept as it is (``create``
        writes only an absent key): the send's own cleanup ends it.

        The context itself is never written, so no other sender's claim is undone.
        A failure is logged, redacted, and never raised: the cancellation goes on,
        and the claim is left naming a task nobody creates, as a sender that died
        there leaves it."""
        try:
            ctx = await self._records.context(
                record.tenant, record.caller, record.agent, record.context_id
            )
            if ctx is not None and ctx.latest_task_id == record.task_id:
                ended = own_end(record.model_copy(update=self._ended()))
                await self._records.create(ended)
        except Exception as exc:  # noqa: BLE001 - the cancellation is raised instead
            _log_failure(
                logging.WARNING,
                record.task_id,
                UNFREED,
                exc,
            )

    async def _free_context(
        self,
        tenant: str,
        caller: str,
        agent: str,
        shown: str,
        context_id: str,
    ) -> ContextRecord:
        """The conversation ``context_id``, which any new task may join: no send
        makes a conversation busy (MAIL-32).

        Raises:
            ContextNotFound: there is no such conversation, or it is ``agent``'s own
                with ``caller``. Only the caller, who received it, is told that.
        """
        refusal = NO_CONTEXT
        if is_key_safe(context_id):
            ctx = await self._records.context(tenant, caller, agent, context_id)
            if ctx is not None:
                return ctx
            theirs = await self._records.context(tenant, agent, caller, context_id)
            if theirs is not None:
                refusal = THEIR_CONTEXT
        raise ContextNotFound.worded(refusal, context=context_id, agent=shown)

    async def start(self, tenant: str, task_id: str, turn: int) -> str:
        """Queues turn ``turn`` of the task, in its tenant, on Docket (STA-7); returns
        its key."""
        return await self._turns.enqueue(tenant, task_id, turn)

    async def run_turn(
        self,
        tenant: str,
        task_id: str,
        number: int,
        *,
        runner: str,
        progress: Progress | None = None,
    ) -> TaskRecord:
        """Runs turn ``number`` to its result and stores it; returns the record.

        Claims the task for ``runner`` before sending, and never sends a turn twice:
        a redelivered turn is marked failed (STA-9, STA-11). The claim of a first turn
        takes the context's cursor (BCK-19). Stores the backend's cursor on the
        context, or forgets the context, before the result, so a turn claimed once
        this task has ended reads the new one. Whatever backend answered, its
        ``status_message`` is stored with URL userinfo and the agent's secrets
        removed (BCK-15). Cancelled, it marks the task cancelled and re-raises.

        An ``mcp:`` runner (path A) listens on ``cancel_topic`` from before its
        claim, so ``cancel`` on any replica reaches it. That cancel ends the turn the
        same way, and the cancelled record is returned: the execution itself was not
        cancelled.

        Raises:
            TaskNotFound: there is no such task.
        """
        if not runner.startswith(MCP_RUNNER):
            return await self._claim_and_run(
                tenant, task_id, number, runner, progress, None
            )
        # Open before the claim: a cancel published once the task names this runner
        # is always heard.
        async with self._bus.listen(cancel_topic(tenant, task_id)) as cancels:
            return await self._claim_and_run(
                tenant, task_id, number, runner, progress, cancels
            )

    async def _claim_and_run(
        self,
        tenant: str,
        task_id: str,
        number: int,
        runner: str,
        progress: Progress | None,
        cancels: AsyncIterator[object] | None,
    ) -> TaskRecord:
        cursor: str | None = None
        if number == 1:
            found = await self._records.get(tenant, task_id)
            if found is not None and await self._behind_head(found):
                # A guard: no door or check queues such a turn (STA-18).
                await self._turns.recheck(tenant, task_id, number)
                return found
            cursor = await self._cursor(found)

        def claim(old: TaskRecord) -> TaskRecord | None:
            if old.state in TERMINAL_STATES:
                return _released(old, runner)  # a cancel left this runner's key
            if sum(m.role == "user" for m in old.messages) > number:
                return None  # this turn was answered: a later turn is the task's
            if old.job is not None and old.turn >= number:
                return None  # sent, and pending: its timers carry it (STA-11)
            if old.runner_key not in (None, runner):
                return None  # another runner holds it
            if old.turn >= number and old.state != TaskState.WORKING:
                return None  # this turn is done already
            update: dict[str, Any] = {
                "runner_key": runner,
                "turn": number,
                "state": TaskState.WORKING,
            }
            if old.status_message == WAITING:
                update["status_message"] = None  # its turn has started (STA-17)
            redelivered = old.runner_key is not None or "sent_turn" in old.backend_state
            if cursor is not None and not redelivered:
                # A redelivery keeps the cursor its first claim took (BCK-19).
                update["backend_state"] = {**old.backend_state, "cursor": cursor}
            return old.model_copy(update=update)

        record = self._found(
            task_id,
            await self._records.update(tenant, task_id, claim),
        )
        if not (_holds(record, runner) and record.turn == number):
            return record
        running = (tenant, task_id)
        self._running[running] = runner
        try:
            return await self._run_claimed(record, number, runner, progress, cancels)
        finally:
            if self._running.get(running) == runner:
                del self._running[running]

    def _queues(self, agent: str) -> bool:
        """Whether a task to the configured agent ``agent`` joins its conversation's
        queue: its backend entry's ``queue`` (BCK-31). Mail never does (MAIL-32)."""
        namespace, name = address(agent)
        return self._backends.resolved(name, namespace).queue

    async def _behind_head(self, record: TaskRecord) -> bool:
        """Whether ``record`` is a task that has not run, behind its queue's head
        (STA-17). A task with ``queue`` false never reads the queue."""
        return (
            record.queue
            and record.state == TaskState.SUBMITTED
            and record.turn == 0
            and not await self._records.is_head(record)
        )

    async def _cursor(self, record: TaskRecord | None) -> str | None:
        """The ``backend_cursor`` of the conversation ``record`` is on, which its first
        turn takes when claimed (BCK-19); None without a task, a context or a cursor."""
        if record is None:
            return None
        ctx = await self._records.context(
            record.tenant, record.caller, record.agent, record.context_id
        )
        return None if ctx is None else ctx.backend_cursor

    async def requeue(self, tenant: str, task_id: str, number: int) -> None:
        """A waiting task's fallback check (STA-18): nothing for a task that has ended
        or has run turn ``number``; its turn queued once it is its queue's head; the
        check armed again while it is behind one."""
        record = await self._records.get(tenant, task_id)
        if record is None or record.state in TERMINAL_STATES or record.turn >= number:
            return
        if await self._records.is_head(record):
            await self._turns.enqueue(tenant, task_id, number)
        else:
            await self._turns.recheck(tenant, task_id, number)

    async def _interrupted(self, record: TaskRecord, runner: str) -> TaskRecord:
        """STA-11: the turn was sent by a runner that never stored its result, so
        what the backend did is unknown. It fails rather than send again."""

        def fail(old: TaskRecord) -> TaskRecord | None:
            if not _holds(old, runner):
                return _released(old, runner)  # a cancel came first
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": INTERRUPTED,
                    "pending_inputs": [],
                    "runner_key": None,
                }
            )

        return self._found(
            record.task_id,
            await self._records.update(
                record.tenant,
                record.task_id,
                fail,
            ),
        )

    async def _run_claimed(
        self,
        record: TaskRecord,
        number: int,
        runner: str,
        progress: Progress | None,
        cancels: AsyncIterator[object] | None,
    ) -> TaskRecord:
        """Step 2's guard (STA-11), or steps 3 to 7, of a claimed turn, and the cleanup
        when it is cancelled (STA-13, MCP-17): the task is marked cancelled and the
        backend told, shielded, then the cancellation goes on.

        With ``cancels``, a message naming ``runner`` cancels steps 3 to 7 alone: the
        same cleanup runs, and the record is returned."""
        try:
            if record.backend_state.get("sent_turn") == number:
                return await self._interrupted(record, runner)
            if cancels is None:
                return await self._send_and_store(record, number, runner, progress)
            return await self._send_listening(record, number, runner, progress, cancels)
        except anyio.get_cancelled_exc_class():
            await self._cancelled(record, runner)
            raise

    async def _send_listening(
        self,
        record: TaskRecord,
        number: int,
        runner: str,
        progress: Progress | None,
        cancels: AsyncIterator[object],
    ) -> TaskRecord:
        """``_send_and_store`` beside a listener on ``cancels`` (Branch 2). A message
        naming ``runner`` cancels the send's scope, not the caller's."""
        send = anyio.CancelScope()

        async def listen() -> None:
            try:
                async for message in cancels:
                    if message == runner:
                        send.cancel()
                        return
            except Exception as exc:  # noqa: BLE001 - the store's guards still hold a cancel
                _log_failure(
                    logging.WARNING, record.task_id, "its cancel listener failed", exc
                )

        applied: TaskRecord | None = None
        failure: BaseException | None = None
        async with anyio.create_task_group() as group:
            group.start_soon(listen)
            try:
                with send:
                    applied = await self._send_and_store(
                        record, number, runner, progress
                    )
            except anyio.get_cancelled_exc_class():
                raise  # the caller's cancel (MCP-17): the group lets it through
            except BaseException as exc:  # noqa: BLE001 - raised below, outside the group
                failure = exc
            finally:
                group.cancel_scope.cancel()
        # Raised inside, the task group would wrap it in an exception group.
        if failure is not None:
            raise failure
        if applied is not None:
            return applied
        # The hub's cancel: the same cleanup as MCP-17's, without the re-raise.
        return await self._cancelled(record, runner)

    async def _send_and_store(
        self,
        record: TaskRecord,
        number: int,
        runner: str,
        progress: Progress | None,
    ) -> TaskRecord:
        """Marks the turn sent, sends it, stores the context, then the result."""
        task_id = record.task_id
        wrote = False

        def mark(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = False
            if not _holds(old, runner):
                return _released(old, runner)  # a cancel came first
            if old.backend_state.get("sent_turn") == number:
                return None  # a duplicate under the same key marked it first
            wrote = True
            return old.model_copy(
                update={"backend_state": {**old.backend_state, "sent_turn": number}}
            )

        # The place is taken before the mark, so a turn that waits for one is not yet
        # sent; it is given back once the backend has answered, before anything is
        # stored.
        await self._slots.acquire()
        try:
            marked = self._found(
                task_id,
                await self._records.update(
                    record.tenant,
                    task_id,
                    mark,
                ),
            )
            if not (wrote and _holds(marked, runner)):
                return marked

            line: Line | None = None
            secrets: list[str] = []
            interval = self.settings.poll_interval
            reported_at = -math.inf

            async def report(text: str) -> None:
                # A streaming backend reports every delta: store at most one text per
                # poll_interval, the latest, and drop the rest. Apply overwrites the
                # status at the end. The caller's hook follows the same throttle.
                nonlocal reported_at
                now = monotonic()
                if now - reported_at < interval:
                    return
                reported_at = now
                shown = redact(text, secrets)
                try:
                    await self._records.progress(
                        record.tenant,
                        task_id,
                        shown,
                    )
                except Exception as exc:  # noqa: BLE001 - progress never fails the turn (ruling 2)
                    _log_failure(
                        logging.WARNING,
                        task_id,
                        "its progress wasn't stored",
                        exc,
                        secrets,
                    )
                if progress is not None:
                    try:
                        await progress(shown)
                    except Exception as exc:  # noqa: BLE001 - progress never fails the turn (ruling 2)
                        _log_failure(
                            logging.WARNING,
                            task_id,
                            "a progress callback failed",
                            exc,
                            secrets,
                        )

            try:
                try:
                    line = await self._line(marked.agent)
                except KeyError:
                    line = None  # BCK-39: gone; a backend's KeyError is not this
                if line is None:
                    gone = self._gone(marked.agent)
                    log.warning("task %s: %s", task_id, gone)
                    result = TurnResult(state=TaskState.FAILED, status_message=gone)
                else:
                    secrets = _secrets_of(line)
                    text, inputs = _turn_input(marked, number)
                    sent_at = datetime.now(UTC)
                    if inputs is not None:
                        result = await line.answer(
                            marked, inputs, text or None, progress=report
                        )
                    else:
                        result = await line.send(marked, text, progress=report)
            except UnknownInputError:
                result = TurnResult(state=TaskState.FAILED, status_message=NOT_PENDING)
            except NoCredential:
                # CFG-23: only the type, with no traceback; this request was not
                # sent (an earlier one of the same turn may have been).
                log.warning(
                    "task %s: the agent's backend failed (NoCredential)", task_id
                )
                result = TurnResult(
                    state=TaskState.FAILED, status_message=NO_CREDENTIAL
                )
            except Exception as exc:  # noqa: BLE001 - a backend's failure fails the task (MCP-22)
                _log_failure(
                    logging.ERROR, task_id, "the agent's backend failed", exc, secrets
                )
                result = TurnResult(
                    state=TaskState.FAILED,
                    status_message=f"the agent's backend failed ({type(exc).__name__})",
                )
        finally:
            self._slots.release()

        if line is not None and result.job is not None:
            return await self._store_pending(
                marked, _redacted(result, secrets), line, secrets, runner, sent_at
            )
        return await self._store_result(
            marked, result, line, secrets, lambda old: _holds(old, runner)
        )

    async def _store_result(
        self,
        record: TaskRecord,
        result: TurnResult,
        line: Line | None,
        secrets: list[str],
        guard: Callable[[TaskRecord], bool],
    ) -> TaskRecord:
        """Stores a backend's result on ``record``'s task: the context, then the
        result, redacted (BCK-15), by compare-and-set only while ``guard(old)`` holds,
        then the #32 cancel of a failed result that left a background response.

        ``guard`` says whether the result may still apply: held by this runner, for a
        turn; ``working`` at that turn with that ``job``, for a check. ``record`` is
        the task as its writer read it; when it names a runner, a result the guard
        refuses releases that runner's key from a task a cancel ended; when it names
        none (a check or an event), a task the guard refuses is returned as read,
        with no context written. Returns the task as stored."""
        task_id = record.task_id
        runner = record.runner_key

        if runner is None:
            # A check or an event holds no claim on the conversation: one that lost
            # to another write moves no cursor (BCK-33).
            current = await self._records.get(record.tenant, task_id)
            if current is None or not guard(current):
                return self._found(task_id, current)

        # The context first: until the result is applied the task is working, so a
        # turn claimed once it has ended takes the new cursor (BCK-19).
        # Shielded: the backend answered, so its conversation moved, and a cancel
        # landing now still writes the cursor (or forgets the context). Out of time,
        # it raises: going on would apply the result over a stale cursor.
        with anyio.fail_after(cleanup.CLEANUP_TIMEOUT, shield=True):
            if result.forget_context:
                await self._records.forget_context(
                    record.tenant,
                    record.caller,
                    record.agent,
                    record.context_id,
                )
            elif result.cursor is not None:
                await self._records.set_cursor(
                    record.tenant,
                    record.caller,
                    record.agent,
                    record.context_id,
                    result.cursor,
                    task_id=task_id,
                )

        result = _redacted(result, secrets)
        status = result.status_message

        if result.state == TaskState.INPUT_REQUIRED:
            # Armed before the write, so a crash after it still ends the wait (STA-16).
            await self._arm_input(record.tenant, task_id, record.turn)

        wrote = False

        def apply(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = guard(old)
            if not wrote:
                # A cancel won, or the task moved on.
                return None if runner is None else _released(old, runner)
            return finished(old, result, status)

        applied = self._found(
            task_id,
            await self._records.update(
                record.tenant,
                task_id,
                apply,
            ),
        )

        # #32: a failed turn may have left work running at the agent, whatever its
        # kind; a backend with nothing running sends nothing (BCK-33). A check that
        # lost tells nothing: whoever ended the task tells the backend (BCK-16), and
        # a task that moved on may wait on another job.
        if (
            line is not None
            and (wrote or runner is not None)
            and result.state == TaskState.FAILED
        ):
            try:
                await line.cancel(applied)
            except Exception as exc:  # noqa: BLE001 - cancel is best effort (#32)
                _log_failure(
                    logging.WARNING,
                    task_id,
                    "its backend's cancel failed",
                    exc,
                    secrets,
                )
        return applied

    async def _store_pending(
        self,
        record: TaskRecord,
        result: TurnResult,
        line: Line,
        secrets: list[str],
        runner: str,
        sent_at: datetime,
    ) -> TaskRecord:
        """Stores a pending result, already redacted, on the task ``runner`` holds
        (BCK-32): the ``job:`` timer at ``sent_at`` plus the agent's ``job_timeout``
        and the first ``check:``, then the response index, then the write, which lets
        go of the worker. A task a cancel ended first keeps its end, and the backend
        is told to cancel the job nobody waits on (BCK-16).

        The backend has answered, so its job runs on: a cancel of this run that lands
        before the write lands is held while all three are done again, shielded, and
        then goes on. The end it writes then finds the task pending, and queues the
        job's one cancel (``unjob:``). Out of time there, the shield logs and the
        cancel goes on, and the job is told here, as for a task ended first."""
        tenant, task_id, turn = record.tenant, record.task_id, record.turn
        deadline = sent_at + timedelta(seconds=line.agent.job_timeout)
        wrote = False

        def apply(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            if old.runner_key is None and _waits_on(old, turn, result.job):
                wrote = True
                return None  # its own write, landed before a cancel cut this run
            wrote = _holds(old, runner)
            if not wrote:
                return _released(old, runner)  # a cancel won
            return pending_at(old, result, BACKGROUND)

        async def pend() -> TaskRecord:
            try:
                await self._jobs.arm(tenant, task_id, turn, deadline)
            except Exception as exc:  # noqa: BLE001 - arming is best effort (BCK-32)
                log.warning(
                    "task %s: its job's timers weren't armed (%s)",
                    task_id,
                    type(exc).__name__,
                )
            try:
                await self._records.index_job(
                    line.agent.backend or "", result.job or "", tenant, task_id
                )
            except Exception as exc:  # noqa: BLE001 - its checks find the result anyway
                log.warning(
                    "task %s: its job wasn't indexed (%s)", task_id, type(exc).__name__
                )
            return self._found(
                task_id, await self._records.update(tenant, task_id, apply)
            )

        try:
            applied = await pend()
        except anyio.get_cancelled_exc_class():
            with cleanup.shielded(UNPENDED, task_id):
                try:
                    await pend()
                except Exception as exc:  # noqa: BLE001 - the cancellation goes on
                    _log_failure(logging.WARNING, task_id, UNPENDED, exc, secrets)
            if not wrote:
                with cleanup.shielded("its job's cancel failed", task_id):
                    await self._cancel_job(record, result, line, secrets)
            raise
        if not wrote:
            await self._cancel_job(applied, result, line, secrets)
        return applied

    async def _cancel_job(
        self, record: TaskRecord, result: TurnResult, line: Line, secrets: list[str]
    ) -> None:
        """A pending result no task will carry: its timers go, and the backend is
        told to cancel its job, best effort (BCK-16)."""
        tenant, task_id, turn = record.tenant, record.task_id, record.turn
        await self._jobs.drop(tenant, task_id, turn, check=True, limit=True)
        try:
            # The job's own id is in the result's state, never in the ended task's.
            await line.cancel(
                record.model_copy(update={"backend_state": result.backend_state})
            )
        except Exception as exc:  # noqa: BLE001 - cancel is best effort (BCK-16)
            _log_failure(
                logging.WARNING, task_id, "its backend's cancel failed", exc, secrets
            )

    async def _arm_input(self, tenant: str, task_id: str, turn: int) -> None:
        """Arms the input timeout of ``turn``'s wait, best effort (STA-16): a failure
        is one warning naming its type, and the turn's result is written all the
        same."""
        when = datetime.now(UTC) + timedelta(seconds=self.settings.input_timeout)
        try:
            await self._inputs.schedule(tenant, task_id, turn, when)
        except Exception as exc:  # noqa: BLE001 - the timeout is best effort (STA-16)
            log.warning(
                "task %s: its input timeout wasn't armed (%s)",
                task_id,
                type(exc).__name__,
            )

    async def input_lapsed(
        self, tenant: str, task_id: str, turn: int
    ) -> TaskRecord | None:
        """``input:<task_id>:<turn>`` fired (STA-16): a task still ``input_required``
        at ``turn`` waited ``hub.input_timeout`` unanswered. It is failed with
        ``NO_INPUT_ANSWER`` and no pending inputs, by compare-and-set, and then its
        backend is told to cancel, best effort; the backend is sent no rejection. A
        task that moved on (answered, ended, or at a later turn) or is missing is
        left as it is. Returns the task as written, or None when nothing was."""
        wrote = False

        def fail(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = old.state == TaskState.INPUT_REQUIRED and old.turn == turn
            if not wrote:
                return None
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": NO_INPUT_ANSWER,
                    "pending_inputs": [],
                }
            )

        stored = await self._records.update(tenant, task_id, fail)
        if not (wrote and stored is not None):
            return None
        await self._cancel_backend(stored, "its backend's cancel failed")
        return stored

    async def check_job(
        self, tenant: str, task_id: str, turn: int, attempt: int
    ) -> None:
        """``check:<task_id>:<turn>`` fired: check ``attempt`` of a pending job
        (BCK-33). Only a task ``working`` at ``turn`` with its ``job`` is checked. A
        result is stored as a turn's is (``_store_result``), only while the task is
        still at that turn with that job, and then the ``job:`` timer is dropped,
        never this ``check:``: cancelling it would cut this run (BCK-32). An
        unfinished job, or a check that failed, arms check ``attempt + 1`` under the
        same key. A task still under its runner, its pending write not landed yet, is
        armed again without a call while ``attempt < EARLY_CHECKS``. A task whose
        agent left is failed with ``_gone``'s text (BCK-39), and one that is
        unresolved with ``NO_CREDENTIAL`` (CFG-23), its job limit dropped. A token that
        can't be read on a resolved agent is a failed check: armed again. Anything else
        ends the chain."""
        after: float | None = None
        try:
            record = await self._records.get(tenant, task_id)
            if (
                record is None
                or record.state != TaskState.WORKING
                or record.turn != turn
            ):
                return  # ended, missing or moved on: the chain ends
            if record.job is None:
                if record.runner_key is None or attempt >= jobs.EARLY_CHECKS:
                    return
            else:
                try:
                    line = await self._line(record.agent)
                except KeyError:
                    await self._fail_job(record, self._gone(record.agent), limit=True)
                    return
                except NoCredential:
                    await self._fail_job(record, NO_CREDENTIAL, limit=True)
                    return
                async with self._slots:
                    result = await line.check(record)
                if result.job is None:
                    await self._store_checked(record, result, line)
                    return
                after = result.check_after
        except Exception as exc:  # noqa: BLE001 - checked again; the job limit bounds it (BCK-34)
            log.warning(
                "task %s: its job's check failed (%s)", task_id, type(exc).__name__
            )
        await self._jobs.recheck(
            tenant, task_id, turn, attempt + 1, jobs.pause(attempt, after)
        )

    async def _store_checked(
        self,
        record: TaskRecord,
        result: TurnResult,
        line: Line,
        *,
        event: bool = False,
    ) -> None:
        """Stores a check's result, or an ``event``'s, on ``record``'s pending task,
        while it is still ``working`` at that turn with that ``job``: the first write
        to land wins, and the other writes nothing (BCK-35). When it applied, the job
        limit goes (BCK-33), and for an event the ``check:`` timer too, as an event
        runs under neither (BCK-32)."""
        job = record.job
        won = False

        def pending(old: TaskRecord) -> bool:
            nonlocal won
            won = _waits_on(old, record.turn, job)
            return won

        await self._store_result(record, result, line, _secrets_of(line), pending)
        if won:
            await self._jobs.drop(
                record.tenant, record.task_id, record.turn, check=event, limit=True
            )

    async def job_lapsed(
        self, tenant: str, task_id: str, turn: int
    ) -> TaskRecord | None:
        """``job:<task_id>:<turn>`` fired: a pending job outlived the agent's
        ``job_timeout`` (BCK-34). A task still ``working`` at ``turn`` on the job it
        was read with is failed (``_fail_job``) with ``JOB_LATE``, ``_gone``'s text
        when its agent left (BCK-39), or ``NO_CREDENTIAL`` when it is unresolved
        (CFG-23). Then its ``check:`` timer is dropped, never
        this ``job:``: cancelling it would cut this run (BCK-32). A task that moved
        on, or is missing, is left as it is. Returns the task as written, or None
        when nothing was."""
        record = await self._records.get(tenant, task_id)
        if record is None or not _waits_on(record, turn, record.job):
            return None
        try:
            line = await self._line(record.agent)
        except KeyError:
            late = self._gone(record.agent)
        except NoCredential:
            late = NO_CREDENTIAL
        else:
            late = JOB_LATE.format(seconds=f"{line.agent.job_timeout:g}")
        return await self._fail_job(record, late, check=True)

    async def _fail_job(
        self, record: TaskRecord, text: str, *, check: bool = False, limit: bool = False
    ) -> TaskRecord | None:
        """Fails ``record``'s pending task with ``text`` and no pending inputs, by
        compare-and-set while it still waits on the job it was read with; its
        ``job`` stays, so the write queues the backend's cancel (``unjob:``, BCK-16).
        Then drops the timers named, never the caller's own (BCK-32). Returns the
        task as written, or None when nothing was."""
        turn, job = record.turn, record.job
        wrote = False

        def fail(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = _waits_on(old, turn, job)
            if not wrote:
                return None
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": text,
                    "pending_inputs": [],
                }
            )

        stored = await self._records.update(record.tenant, record.task_id, fail)
        if not (wrote and stored is not None):
            return None
        await self._jobs.drop(
            record.tenant, record.task_id, turn, check=check, limit=limit
        )
        return stored

    async def unjob(self, tenant: str, task_id: str, turn: int) -> None:
        """``unjob:<task_id>:<turn>`` fired: the one cancel of a job whose task ended
        other than with its result (BCK-16). The ended task's ``backend_state`` names
        the job (``response_id``); its backend is told, best effort. A task missing,
        not ended, at another turn or with no job is left as it is."""
        record = await self._records.get(tenant, task_id)
        if (
            record is None
            or record.job is None
            or record.turn != turn
            or record.state not in TERMINAL_STATES
        ):
            return
        await self._tell_backend(record, "its job's cancel failed")

    async def job_event(self, backend: str, delivery: Delivery, *, now: float) -> None:
        """A signed event to the backends entry ``backend`` (BCK-35), in order: the
        entry and its secret, the signature (``webhooks.verify``), the delivery note,
        made before anything is acted on (a repeat stops here), the backend's reading
        of the body (a body that is not a JSON object, or that it reads nothing from,
        stops here), then the task it names and what it does to it (``_on_event``).

        Only a note this delivery wrote is forgotten: a note write that failed may
        have failed on another delivery's.

        Raises:
            EventsOff: no entry ``backend``, one without ``events_secret`` or whose
                secret can't be read, or a kind whose ``event`` is ``Backend``'s, which
                reads nothing.
            BadSignature: a header is missing, the signature wrong or stale.
            StoreUnavailable: the store failed, or the check couldn't be armed. The
                note, when this delivery wrote it, is forgotten, best effort, so the
                sender's retry is read. Any other failure after the note, a
                cancellation too, forgets it as well, and is raised as it is.
        """
        try:
            entry, kind = self._backends.entry(backend)
        except KeyError:
            raise EventsOff(EVENTS_OFF) from None
        secret = entry.events_secret
        if secret is None or kind.event is Backend.event:
            raise EventsOff(EVENTS_OFF)
        try:
            key = webhooks.key_of(secret)
        except ValueError as exc:
            # A ConfigError's text names the reference: only the type is logged.
            log.warning(
                "backend %s: its events_secret can't be read (%s)",
                backend,
                type(exc).__name__,
            )
            raise EventsOff(EVENTS_OFF) from None
        webhooks.verify(key, delivery, now)
        noted = False
        try:
            noted = await self._records.first_delivery(backend, delivery.webhook_id)
            if not noted:
                return
            body = _json_object(delivery.body)
            if body is None:
                return
            built = await self._backends.built(entry.kind)
            found = built.event(entry, body)
            if found is not None:
                await self._on_event(backend, found)
        except BaseException as exc:
            if noted:
                # Shielded: a hang-up may leave the event unacted on too, and its
                # retry must then be read.
                with cleanup.shielded(UNFORGOTTEN, None):
                    await self._forget_delivery(backend, delivery.webhook_id)
            if isinstance(exc, StoreConflict | StoreUnavailable):
                raise StoreUnavailable("an event's store write failed") from exc
            raise

    async def _on_event(self, backend: str, found: JobEvent) -> None:
        """What an event does to the task it names (BCK-35), when it is one
        (``_event_task``): a whole response that is the job's result is applied as a
        check's would be (``_store_checked``), with no request. An event with only
        the job's id, or whose response is still unfinished, arms the task's
        ``check:`` now (``Jobs.check_now``), and the check brings the result.

        Raises:
            StoreUnavailable: the check couldn't be armed.
        """
        record = await self._event_task(backend, found)
        if record is None:
            return
        payload = found.payload
        # ``check`` takes the job's id from the payload's: only the task's own job's.
        if payload is not None and payload.get("id") == record.job:
            line = await self._line(record.agent)
            result = await line.check(record, payload)
            if result.job is None:
                await self._store_checked(record, result, line, event=True)
                return
        try:
            await self._jobs.check_now(record.tenant, record.task_id, record.turn)
        except Exception as exc:
            raise StoreUnavailable("an event's check wasn't armed") from exc

    async def _event_task(self, backend: str, found: JobEvent) -> TaskRecord | None:
        """The task an event names (BCK-35): the response index's under
        ``found.job``, else, for a whole response, the one its metadata names
        (``found.tenant`` and ``found.task_id``, read from a body signed with the
        backend's secret). None unless it is an agent's on ``backend``, and
        ``working`` waiting on ``found.job``: anything else changes nothing."""
        named = await self._records.job_task(backend, found.job)
        whole = found.payload is not None
        if named is None and whole and found.tenant and found.task_id:
            named = (found.tenant, found.task_id)
        if named is None:
            return None
        tenant, task_id = named
        if not (re.fullmatch(SLUG, tenant) and is_key_safe(task_id)):
            return None
        record = await self._records.get(tenant, task_id)
        if record is None or not _waits_on(record, record.turn, found.job):
            return None
        return record if self._on_backend(record.agent, backend) else None

    def _on_backend(self, agent: str, backend: str) -> bool:
        """Whether the configured agent at ``agent`` is on the backends entry
        ``backend``; never for an agent the config no longer has, nor for an
        unresolved one (CFG-23), whose ``check:`` timer fails its task instead."""
        namespace, name = address(agent)
        try:
            return self._backends.resolved(name, namespace).backend == backend
        except (KeyError, NoCredential):
            return False

    async def _forget_delivery(self, backend: str, webhook_id: str) -> None:
        """Best effort: drops a delivery's note, logging a failure by type."""
        try:
            await self._records.forget_delivery(backend, webhook_id)
        except Exception as exc:  # noqa: BLE001 - best effort (BCK-35)
            log.warning("%s (%s)", UNFORGOTTEN, type(exc).__name__)

    def _ended(self) -> dict[str, object]:
        """How a turn this replica stops ends: failed with STA-14's reason while the
        server stops, else cancelled by its caller (STA-13). Either way it keeps no
        pending inputs."""
        if self._stopping:
            return {
                "state": TaskState.FAILED,
                "status_message": SERVER_STOPPED,
                "pending_inputs": [],
            }
        return {
            "state": TaskState.CANCELLED,
            "status_message": CANCELLED_BY_CALLER,
            "pending_inputs": [],
        }

    async def _cancelled(self, record: TaskRecord, runner: str) -> TaskRecord:
        """A cancelled turn's cleanup, shielded: the task ended with its reason
        (``_ended``) unless it is terminal, the runner's claim released, then the
        backend told, best effort. A cancel that wrote first keeps its own text. A
        task waiting on a job (BCK-32) has its backend told by the ``unjob:`` its
        ending write queued (BCK-16), never here as well. Returns the task as stored,
        or ``record`` when it couldn't be written, in time or at all."""

        def stop(old: TaskRecord) -> TaskRecord | None:
            update: dict = {}
            if old.state not in TERMINAL_STATES:
                update.update(self._ended())
            if old.runner_key == runner:
                update["runner_key"] = None
            if not update:
                return None
            new = old.model_copy(update=update)
            # A cancel (MCP-17) is its sender's own end, never mailed; a stop's
            # failure is mailed (MAIL-34).
            if old.state not in TERMINAL_STATES and not self._stopping:
                new = own_end(new)
            return new

        task_id = record.task_id
        secrets: list[str] = []
        stored: TaskRecord | None = None
        what = "a cancelled turn's cleanup failed"
        with cleanup.shielded(what, task_id):
            try:
                stored = await self._records.update(
                    record.tenant,
                    task_id,
                    stop,
                )
                ended = stored or record
                if ended.job is None:
                    line = await self._line(record.agent)
                    secrets = _secrets_of(line)
                    await line.cancel(ended)
            except Exception as exc:  # noqa: BLE001 - cleanup is best effort (STA-13)
                _log_failure(logging.WARNING, task_id, what, exc, secrets)
        return stored or record

    async def _cancel_backend(self, record: TaskRecord, what: str) -> None:
        """Tells the task's backend to stop, best effort (``_tell_backend``). Mail has
        no backend to tell, and a task waiting on a job (BCK-32) is told by the
        ``unjob:`` the write that ended it queued (BCK-16)."""
        if record.box is not None or record.job is not None:
            return
        await self._tell_backend(record, what)

    async def _tell_backend(self, record: TaskRecord, what: str) -> None:
        """Calls the task's backend's ``cancel``: a failure is logged, redacted, and
        never raised."""
        secrets: list[str] = []
        try:
            line = await self._line(record.agent)
            secrets = _secrets_of(line)
            await line.cancel(record)
        except Exception as exc:  # noqa: BLE001 - a backend's cancel is best effort
            _log_failure(logging.WARNING, record.task_id, what, exc, secrets)

    def _gone(self, agent: str) -> str:
        """What a task of an agent that left is failed with: ``NOT_LISTED`` for a live
        agent no longer in its set (BCK-39), else ``AGENT_GONE``."""
        namespace, _ = address(agent)
        return NOT_LISTED if namespace in self._backends.claimed else AGENT_GONE

    async def _line(self, agent: str) -> Line:
        namespace, name = address(agent)
        return await self._backends.line(name, namespace)

    async def shown(
        self, tenant: str, *identities: str, soft: bool = False
    ) -> dict[str, str]:
        """What is shown for each identity (``Inboxes.shown``, MAIL-24): its plain
        name while it is its name's only inbox, its full address beside another.

        ``soft`` is for a view built after a write, which must not fail it: a failure
        is one WARNING naming its type, and each identity shows its plain name,
        cancellation aside."""
        if not soft:
            return await self._inboxes.shown(tenant, identities)
        try:
            return await self._inboxes.shown(tenant, identities)
        except Exception as exc:  # noqa: BLE001 - what was written stands
            log.warning("a view shows plain names (%s)", type(exc).__name__)
            return {i: shown_name(i) for i in identities}

    async def touch(self, tenant: str, caller: Caller) -> None:
        """A request by ``caller``: its identity's inbox is made when it has none
        (MAIL-23), with who it is (MAIL-24). No name (``NO_NAMES``) has one, so a
        door that forgets to check is safe. Never raises, cancellation aside:
        ``Inboxes.touch`` logs a failure by type."""
        if caller.named:
            await self._inboxes.touch(tenant, caller)

    @staticmethod
    def _found(task_id: str, record: TaskRecord | None) -> TaskRecord:
        if record is None:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        return record

    async def send(
        self,
        tenant: str,
        caller: str,
        request: SendRequest,
        *,
        wait: float | None = None,
        accepted: Callable[[Accepted], None] | None = None,
        scope: Selection = EVERY,
        early: bool = False,
        sender: Person | None = None,
    ) -> TaskRecord:
        """Accepts, starts and waits up to ``wait`` seconds for the task to settle:
        terminal, or waiting on an input. A task still working then is returned as
        it is, never as an error (MCP-13), and so is one whose wait the bus's closing
        stopped (the server stopping), with a warning.

        With ``early``, a new mail task to an inbox that isn't live is returned as it
        was posted, ``submitted``, without the wait (A2A-18): nobody reads it to
        answer in time. A liveness read that fails is logged by type, and the send
        waits as usual. Mail that needs no answer (MAIL-43) is always returned so.

        ``accepted`` is called with what ``accept`` returned before its turn is
        queued.
        ``sender`` is ``accept``'s.

        A turn that can't be queued would never run, and its task would hold the
        conversation until it expired: the task is failed, best effort, and the
        queue's error raised. A caller that hangs up before the turn is queued, inside
        ``accept`` included, leaves it the same way: the task is ended, shielded, as
        ``_ended`` says (cancelled by the caller, or failed while the server stops),
        and the cancellation goes on. A turn a worker has claimed runs on, and one
        queued anyway finds its task ended and sends nothing. Once the turn is queued,
        a hang-up ends only the wait (A2A-10), and records the accepted task as
        returned (``returned``), so its end is mailed (MAIL-34).
        """
        # Minted first, as path A's carried id: a cancel inside ``accept`` still
        # knows its task, and its own message.
        request_id = new_id("tsk")
        task_id = request.task_id or request_id
        message_id = message_id_for(request_id)
        try:
            a = await self.accept(
                tenant,
                caller,
                request,
                task_id=request_id,
                scope=scope,
                queued=True,
                sender=sender,
            )
            if accepted is not None:
                accepted(a)
            await self.enqueue(a, message_id)
        except anyio.get_cancelled_exc_class():
            what = "a hung-up send's task wasn't ended"
            with cleanup.shielded(what, task_id):
                await self._end_unrun(tenant, task_id, message_id, self._ended(), what)
            raise
        if not a.record.needs_answer:
            return a.record
        box = a.record.box
        if early and box is not None and a.record.task_id == request_id:
            try:
                [live] = await self._inboxes.live(tenant, [box])
            except Exception as exc:  # noqa: BLE001 - the mail is posted: wait for it
                log.warning("an inbox's liveness wasn't read (%s)", type(exc).__name__)
                live = True
            if not live:
                return a.record
        try:
            return await self.settle(a.record, wait)
        except anyio.get_cancelled_exc_class():
            # Nobody waits any more: what the caller was given is the accepted task,
            # so its end is mailed (MAIL-34). Shielded, and never raises.
            await self.returned(tenant, caller, a.record)
            raise

    async def enqueue(self, a: Accepted, message_id: str) -> None:
        """Starts the accepted ``a`` on Docket: its turn queued (STA-7). Nothing for
        mail, which its inbox's reader answers (MAIL-23), or for a task that waits
        behind its queue's head, whose fallback is armed (STA-18).

        A turn that can't be queued would never run: the task is failed, best effort,
        and the queue's error raised (``message_id`` is the request's message)."""
        if a.mail or a.waits:
            return
        tenant, task_id = a.record.tenant, a.record.task_id
        try:
            await self.start(tenant, task_id, a.turn)
        except Exception:
            await self._unqueued(tenant, task_id, message_id)
            raise

    async def settle(self, record: TaskRecord, wait: float | None) -> TaskRecord:
        """Waits up to ``wait`` seconds (``clamp_wait``) for ``record``'s task to
        settle, and returns it as it is then: what ``send`` does after its turn is
        queued, and what a send of mail does in place of a turn."""
        task_id = record.task_id
        deadline = monotonic() + self.clamp_wait(wait)
        while True:
            # Every write ends a wait, the claim's and progress's too: wait on past
            # them until the task settles or the time is up.
            try:
                woken = await self._watched(
                    record.tenant,
                    task_id,
                    after=record.version,
                    timeout=max(deadline - monotonic(), 0),
                )
            except WatchStopped:
                # The server is stopping: the task as it is, as when the wait runs
                # out (MCP-13), never a spin until it does.
                log.warning(
                    "task %s: the bus closed under a send; returning the task as it is",
                    task_id,
                )
                return record
            record = self._found(task_id, woken)
            if record.state in SETTLED or monotonic() >= deadline:
                return record

    async def _watched(
        self, tenant: str, task_id: str, *, after: int, timeout: float
    ) -> TaskRecord | None:
        """``TaskRecords.wait``, which ``stop`` ends as the bus closing does: with
        ``WatchStopped`` (MCP-44, STA-14). The drain waits for every execution, a
        path A hold's too, and the bus closes only after it. A ``timeout`` of 0 never
        raises it.

        A cancel its task was asked for and lost below it is raised, on entry and
        after the wait, never in place of a stop's ``WatchStopped`` (MCP-44)."""
        _raise_lost_cancel()
        if timeout <= 0:
            woken = await self._records.wait(tenant, task_id, after=after, timeout=0)
        else:
            waited = False
            with anyio.CancelScope() as scope:
                self._watches.add(scope)
                try:
                    if self._stopping:
                        scope.cancel()
                    woken = await self._records.wait(
                        tenant, task_id, after=after, timeout=timeout
                    )
                    waited = True
                finally:
                    self._watches.discard(scope)
            if not waited:
                raise WatchStopped(task_id)
        # After the scope, whose own cancels anyio took back: only one from outside.
        _raise_lost_cancel()
        return woken

    async def hold(self, record: TaskRecord) -> TaskRecord:
        """Waits with no deadline for ``record``'s task to settle (MCP-12, STA-19):
        what an MCP task's execution does for mail, a queued task and a background
        job. Only the server stopping ends it early, with the task as it is."""
        task_id = record.task_id
        while True:
            try:
                woken = await self._watched(
                    record.tenant,
                    task_id,
                    after=record.version,
                    timeout=HOLD_EVERY,
                )
            except WatchStopped:
                log.warning(
                    "task %s: the bus closed under a hold; returning the task as it is",
                    task_id,
                )
                return record
            record = self._found(task_id, woken)
            if record.state in SETTLED:
                return record

    async def returned(self, tenant: str, caller: str, record: TaskRecord) -> None:
        """Records that a door returned ``record`` to ``caller`` (MAIL-34): what
        every door that sends for its caller calls with what it returns, so an end
        no call returned reaches the sender's outcome list, once
        (``TaskRecords.returned``). Another caller's task, such as the asker's an
        inbox's answer returns, changes nothing.

        Shielded, so a call cut as it returns still records; never raises: a failure
        is one warning by type, and a cancellation goes on after it."""
        what = "its return wasn't recorded"
        task_id = record.task_id
        with cleanup.shielded(what, task_id):
            try:
                await self._records.returned(
                    tenant, caller, task_id, record.state, returned_turn(record)
                )
            except Exception as exc:  # noqa: BLE001 - the return stands
                log.warning("task %s: %s (%s)", task_id, what, type(exc).__name__)

    async def _unqueued(self, tenant: str, task_id: str, message_id: str) -> None:
        """Fails a task whose turn couldn't be queued (``_end_unrun``): the queue's
        error is the one the caller gets."""
        await self._end_unrun(
            tenant,
            task_id,
            message_id,
            {"state": TaskState.FAILED, "status_message": NOT_QUEUED},
            "it wasn't failed unqueued",
        )

    async def _end_unrun(
        self,
        tenant: str,
        task_id: str,
        message_id: str,
        ending: dict[str, object],
        what: str,
    ) -> TaskRecord | None:
        """Writes ``ending`` on a path B task whose turn never ran, while ``_unsent``
        holds with no runner: a turn a worker claimed is left to it, and a task
        another request moved on, or that ended, is left as it is. An answer's take
        kept the inputs it answered pending, for the backend: an ended task has none.

        A failure is logged, redacted, and never raised: the caller's own error, or
        its cancellation, is the one that goes on. Returns the task as written, or
        None when nothing was (an id no key can hold included, for which the store
        isn't asked)."""
        if not is_key_safe(task_id):
            return None
        wrote = False

        def end(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = _unsent(old, message_id, None)
            if not wrote:
                return None
            return own_end(old.model_copy(update={**ending, "pending_inputs": []}))

        try:
            stored = await self._records.update(tenant, task_id, end)
        except Exception as exc:  # noqa: BLE001 - the caller's error is raised instead
            _log_failure(logging.WARNING, task_id, what, exc)
            return None
        return stored if wrote else None

    async def get(
        self, tenant: str, caller: str, task_id: str, *, agent: str | None = None
    ) -> TaskRecord:
        """The caller's task (MCP-18); with ``agent``, only that agent's (an A2A
        endpoint's scope).

        Raises:
            TaskNotFound: no such task, or it is another caller's or, with ``agent``,
                another agent's. An id no key can hold is one, and the store isn't
                asked.
        """
        if not is_key_safe(task_id):
            raise TaskNotFound(f"Task '{task_id}' not found.")
        record = await self._records.get(tenant, task_id)
        if (
            record is None
            or record.caller != caller
            or (agent is not None and record.agent != canonical(agent))
        ):
            raise TaskNotFound(f"Task '{task_id}' not found.")
        return record

    async def wait(
        self,
        tenant: str,
        caller: str,
        task_id: str,
        *,
        after: int | None = None,
        timeout: float,
        agent: str | None = None,
    ) -> TaskRecord:
        """The caller's task once it is past ``after`` (its version now when None),
        terminal or waiting on an input, or as it is after ``timeout`` seconds
        (STA-5).

        Raises:
            TaskNotFound: as ``get``, or it expired while waited on.
            WatchStopped: the bus closed under the wait (``TaskRecords.wait``), or
                the hub stopped (``_watched``): each caller decides what it means.
        """
        record = await self.get(tenant, caller, task_id, agent=agent)
        woken = await self._watched(
            tenant,
            task_id,
            after=record.version if after is None else after,
            timeout=timeout,
        )
        if woken is None:
            raise TaskNotFound(f"Task '{task_id}' not found.")
        return woken

    async def cancel(
        self, tenant: str, caller: str, task_id: str, *, agent: str | None = None
    ) -> TaskRecord:
        """Cancels the caller's task from any replica (STA-13).

        The task is marked cancelled first, so its result is never applied and a
        queued turn's claim finds it cancelled. Then the runner is reached: a path A
        turn over the bus, a Docket turn through Docket, and with no runner the
        backend itself, best effort. The runner's cleanup releases its claim. A
        pending task (BCK-32) has no runner: its timers are dropped, and the
        ``unjob:`` its write queued tells the backend, once (BCK-16).

        Raises:
            TaskNotFound: as ``get``.
            TaskNotCancelable: it is already terminal.
        """
        return await self._cancel(tenant, caller, task_id, agent, dismiss=False)

    async def cancel_parked(self, tenant: str, mcp_task_id: str) -> TaskRecord | None:
        """``tasks/cancel`` of an MCP task path A parked at an input (MCP-17,
        STA-13), heard through ``TaskCancels``: the park index names the task, and
        it is acted on as the caller the index recorded.

        A task still waiting on its input is only dismissed: it stays
        ``input_required`` with its pending inputs. ``tasks/cancel`` says no why, and
        a headless client cancels a task that asks (Dr K, 2026-12-10); an answer,
        ``cancel_task`` or ``hub.input_timeout`` ends it. A task that moved on since
        it parked (answered another way, and working) is cancelled as ``cancel``
        does. An MCP task with no index in ``tenant`` (another tenant's, or never
        parked) changes nothing, and nor does an ended or missing task.

        Returns the task cancelled, or None when nothing was.
        """
        found = await self._records.parked(tenant, mcp_task_id)
        if found is None:
            return None
        task_id, caller = found
        try:
            record = await self._cancel(tenant, caller, task_id, None, dismiss=True)
        except (TaskNotCancelable, TaskNotFound):
            return None
        return record if record.state == TaskState.CANCELLED else None

    async def withdraw(self, tenant: str, caller: str, task_id: str) -> None:
        """A path A wait cancelled (MCP-17): on mail (MAIL-23), on a task behind its
        queue's head (MCP-12), or on a pending task (BCK-32). The task is cancelled
        as ``cancel`` does, unless the hub is stopping (a stop ends the wait, not the
        task); mail's message stays in its box. Never raises: a task already ended or
        missing is left, and any other failure is one warning naming its type."""
        if self._stopping:
            return
        try:
            await self.cancel(tenant, caller, task_id)
        except (TaskNotCancelable, TaskNotFound):
            return
        except Exception as exc:  # noqa: BLE001 - the caller's cancellation goes on
            log.warning(
                "task %s: a cancelled wait's task wasn't cancelled (%s)",
                task_id,
                type(exc).__name__,
            )

    async def _cancel(
        self,
        tenant: str,
        caller: str,
        task_id: str,
        agent: str | None,
        *,
        dismiss: bool,
    ) -> TaskRecord:
        """``cancel``'s compare-and-set and its runner's reach. With ``dismiss``, a
        task in ``input_required`` is left as it is, and returned as it is."""
        await self.get(tenant, caller, task_id, agent=agent)
        wrote = False

        def cancel(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = old.state not in TERMINAL_STATES and not (
                dismiss and old.state == TaskState.INPUT_REQUIRED
            )
            if not wrote:
                return None
            # The runner_key stays: the runner clears its own. Its sender ended it,
            # so it is never mailed (MAIL-34).
            return own_end(
                old.model_copy(
                    update={
                        "state": TaskState.CANCELLED,
                        "status_message": CANCELLED_BY_CALLER,
                        "pending_inputs": [],
                    }
                )
            )

        # Shielded with its hooks: a request cut once its write landed still queues
        # a pending job's cancel (``unjob:``, BCK-16), which nothing else would. Out
        # of time, it fails as a store error does.
        with anyio.fail_after(cleanup.CLEANUP_TIMEOUT, shield=True):
            stored = await self._records.update(tenant, task_id, cancel)
        record = self._found(task_id, stored)
        if not wrote:
            if record.state not in TERMINAL_STATES:
                return record  # dismissed: it still waits on its input
            raise TaskNotCancelable(f"Task '{task_id}' is already {record.state}.")
        if record.box is not None:
            await self._mail.disarm(tenant, task_id)  # MAIL-16, as ``_complete``
        if record.job is not None:
            # Nobody will check or end the job now (BCK-32); ``unjob:`` tells its
            # backend (BCK-16).
            await self._jobs.drop(tenant, task_id, record.turn, check=True, limit=True)
        await self._reach_runner(record)
        return record

    async def abandon(
        self, tenant: str, task_id: str, runner: str, *, message_id: str
    ) -> TaskRecord | None:
        """Ends a task a path A execution was cancelled on before its turn ran (its
        claim may be written): as ``_cancelled`` does, cancelled by the caller, or
        failed while the server stops. Nothing was sent, so no backend is told; a
        pending task's (BCK-32) job is cancelled by the ``unjob:`` its end queues.

        Only while the task is submitted or working, unclaimed or under ``runner``,
        its latest user message is ``message_id``, the execution's own (an abandoned
        answer never ends a turn another request started), and the turn that message
        starts isn't marked sent: a sent turn's outcome is unknown, so it stays
        STA-11's (failed on redelivery) or the caller's cancel. Returns the task as
        written, or None when nothing was (a missing task included, and an id no key
        can hold, for which the store isn't asked).
        """
        if not is_key_safe(task_id):
            return None
        wrote = False

        def end(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = _unsent(old, message_id, runner)
            if not wrote:
                return None
            ended = old.model_copy(update={**self._ended(), "runner_key": None})
            return own_end(ended)

        stored = await self._records.update(tenant, task_id, end)
        return stored if wrote else None

    async def park(self, tenant: str, mcp_task_id: str, record: TaskRecord) -> bool:
        """Whether path A parks its MCP task ``mcp_task_id`` on ``record`` (MCP-15):
        only a task in ``input_required`` with pending inputs. When it does, the
        park index notes it (``TaskRecords.park``), so ``tasks/cancel`` of that MCP
        task reaches the hub. The index is best effort: a store that fails to note it
        is one warning naming its type, and the task parks all the same."""
        if record.state != TaskState.INPUT_REQUIRED or not record.pending_inputs:
            return False
        try:
            await self._records.park(tenant, mcp_task_id, record.task_id, record.caller)
        except Exception as exc:  # noqa: BLE001 - the index is best effort
            log.warning(
                "task %s: its park wasn't noted (%s)",
                record.task_id,
                type(exc).__name__,
            )
        return True

    async def mail_wait(self, tenant: str, mcp_task_id: str, task_id: str) -> None:
        """Notes that path A's MCP task ``mcp_task_id`` waits for ``task_id``'s mail,
        so ``poll_after`` slows its polls. Best effort: a store that fails to note it
        is one warning naming its type, and the polls stay at ``hub.poll_interval``."""
        try:
            await self._records.mail_wait(tenant, mcp_task_id)
        except Exception as exc:  # noqa: BLE001 - the wait goes on
            log.warning(
                "task %s: its wait for mail wasn't noted (%s)",
                task_id,
                type(exc).__name__,
            )

    async def poll_after(self, tenant: str, mcp_task_id: str, waited: float) -> float:
        """The seconds a client is told to wait before it polls the MCP task
        ``mcp_task_id``, ``waited`` seconds old, again (MCP-44): ``hub.poll_interval``,
        and for a wait on mail ``MAIL_POLL_SHARE`` of ``waited`` once that is more, up
        to ``MAIL_POLL_MAX``."""
        base = self.settings.poll_interval
        slower = min(waited * MAIL_POLL_SHARE, MAIL_POLL_MAX)
        if slower <= base or not await self._records.waits_for_mail(
            tenant, mcp_task_id
        ):
            return base
        return slower

    async def _reach_runner(self, record: TaskRecord) -> None:
        """Tells whoever runs ``record``'s turn that it is cancelled, best effort: a
        failure is logged, and the record already says cancelled. A path A runner
        nobody hears is gone, so its key is cleared here."""
        key = record.runner_key

        def release(old: TaskRecord) -> TaskRecord | None:
            if old.runner_key != key:
                return None
            return old.model_copy(update={"runner_key": None})

        try:
            if key is None:
                await self._cancel_backend(record, "its backend's cancel failed")
            elif key.startswith(MCP_RUNNER):
                heard = await self._bus.publish(
                    cancel_topic(
                        record.tenant,
                        record.task_id,
                    ),
                    key,
                )
                if not heard:
                    # The replica that ran it is gone: nobody else will tell the
                    # backend, or clear its key.
                    await self._cancel_backend(record, "its backend's cancel failed")
                    await self._records.update(
                        record.tenant,
                        record.task_id,
                        release,
                    )
            else:
                await self._turns.cancel(key)
        except Exception as exc:  # noqa: BLE001 - the cancel is stored already (STA-13)
            _log_failure(logging.WARNING, record.task_id, "its runner wasn't told", exc)

    async def list_tasks(self, tenant: str, caller: str, query: TaskQuery) -> TaskPage:
        """The caller's tasks for one agent (A2A-13)."""
        return await self._records.list(tenant, caller, query)

    async def stop(self) -> None:
        """Fails every turn this replica can't finish before it stops (STA-14).

        Every task wait here ends first (``_watched``), so a held path A send returns
        its task as it is (MCP-44) rather than keep the drain waiting.
        Each task still working under the runner here is failed, then their backends
        told, best effort; nothing is raised. Both together take at most
        ``CLEANUP_TIMEOUT``, however many turns run. Queued turns stay on Docket. The
        drain then waits for the running turns, never cancelling them (Docket's worker
        gathers its active work): each ends when its backend answers, and finds its
        task terminal, so its result is never applied. A turn claimed after this loop
        (claims are never refused) and then cancelled is failed the same way by its
        cleanup, which reads ``_stopping``.
        """
        self._stopping = True
        for scope in list(self._watches):
            scope.cancel()  # each wait ends with ``WatchStopped`` (``_watched``)
        running = list(self._running.items())
        unwritten = len(running)
        failed: list[TaskRecord] = []
        with anyio.move_on_after(cleanup.CLEANUP_TIMEOUT) as scope:
            # Every write before any backend: slow backends must not use up the time
            # the writes need.
            for (tenant, task_id), runner in running:
                try:
                    record = await self._fail_running(tenant, task_id, runner)
                except Exception as exc:  # noqa: BLE001 - stop never raises (STA-14)
                    what = "it wasn't failed at stop"
                    _log_failure(logging.WARNING, task_id, what, exc)
                    continue
                unwritten -= 1
                if record is not None:
                    failed.append(record)
            for record in failed:
                await self._cancel_backend(record, "its backend's cancel failed")
        if scope.cancelled_caught:
            log.warning(
                "the stop ran out of time; running tasks not failed: %d", unwritten
            )

    async def _fail_running(
        self, tenant: str, task_id: str, runner: str
    ) -> TaskRecord | None:
        """Fails the task with STA-14's reason while ``runner`` holds it. Returns it as
        written, or None when nothing was."""
        wrote = False

        def fail(old: TaskRecord) -> TaskRecord | None:
            nonlocal wrote
            wrote = _holds(old, runner)
            if not wrote:
                return None
            return old.model_copy(
                update={
                    "state": TaskState.FAILED,
                    "status_message": SERVER_STOPPED,
                    "pending_inputs": [],
                    "runner_key": None,
                }
            )

        record = await self._records.update(tenant, task_id, fail)
        return record if wrote else None
