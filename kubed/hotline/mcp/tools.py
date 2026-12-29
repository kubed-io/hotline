"""The tools: ``send_message`` and ``cancel_task``. Each is its arguments, a call on
the hub, and a view of the answer: no rule lives here. The agents are read at
``a2a://agents``, a task at ``a2a://tasks/{task_id}`` and the caller's mail at
``a2a://inbox`` (``library.py``). A task waiting on input is answered with
``send_message(..., task_id, inputs)`` (MCP-35), and cancelled with ``cancel_task``
or, by a tasks client, MCP ``tasks/cancel`` (MCP-17).

A tool has no identity argument: the caller is the request's (MCP-37), read with
``caller_of()`` in the body. In ``send_message`` that is required: as an MCP task, its
body runs on the Docket worker, outside any call, where kubed-mcp resolves only what
lives until shutdown, and ``Caller`` is built per call. ``caller_of()`` there reads the
caller the carry snapshotted (MCP-16).

The input schema is the function's own parameters, so a description or a bound
changed here changes ``tools/list``, the wiki's Tools page and nothing else.

``send_message`` runs one of two ways (MCP-12, MCP-13). Called as an MCP task, its
execution is the turn's runner: it accepts and runs the turn inline, and queues
nothing (path A, QUE-10); at an input it parks, asking one form that ``tasks/update``
answers (``inputs.py``, MCP-15). Called plainly, it accepts, queues the turn on Docket
and waits up to ``wait_seconds`` (path B). As an MCP task it waits on mail, a queued
task or a background job with no deadline, until the task settles (``Hub.hold``).

Either way its result is the ``TaskView`` JSON, then the links to what to read next
(``hints.py``, MCP-33); ``structuredContent`` is the view alone. ``deliver`` returns
the view, so an agent tool, rewritten to ``send_message``, ends the same way, and so
does ``cancel_task``.
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, cast

import anyio
from kubed.mcp import Context, Inject, ToolError, ToolResult
from kubed.mcp.protocol import TaskConfig, ToolAnnotations, types
from kubed.mcp.store import StoreConflict, StoreUnavailable
from kubed.mcp.tasks import heartbeat
from pydantic import Field, StrictBool, StrictStr

from ..backends import Answer
from ..backends.sanitize import redact
from ..caller import Caller, caller_of, carried_task
from ..config import HubSettings, address, canonical, display
from ..domain import (
    HotlineError,
    InvalidRequest,
    SendRequest,
    TaskNotAcceptingInput,
    TaskRecord,
    TaskState,
    WatchStopped,
    new_id,
)
from ..hub import Accepted, Hub
from ..hub.cleanup import shielded
from ..hub.hub import MCP_RUNNER, message_id_for, turn_of
from ..views import TaskView
from . import hints
from . import inputs as forms  # ``inputs`` is send_message's argument
from .hints import RUNNING

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

log = logging.getLogger(__name__)

# Seconds between the progress reports a send_message call makes while it waits on
# its turn (MCP-14).
BEAT_EVERY = 5.0

# MCP-22: a store or queue failure before any task exists. Once ``deliver`` has
# accepted one, the text names it to poll (``POLL_*``): sending again would start a
# second task.
STORE_BUSY = "Hotline's store is busy; try again."
STORE_DOWN = "Hotline's store can't be reached; try again."
FAILED = "Hotline couldn't take the call ({type}); try again."
POLL_BUSY = "Hotline's store is busy; read a2a://tasks/{task_id}."
POLL_DOWN = "Hotline's store can't be reached; read a2a://tasks/{task_id}."
POLL_FAILED = "Hotline couldn't finish the call ({type}); read a2a://tasks/{task_id}."

# MCP-11: a send that answered a mail task (MAIL-33). It names no address, so it
# needs no prefix.
ANSWERED_MAIL = (
    "This answered task '{task_id}' from '{asker}'; it is completed with your message."
)

# Beside it, the other tasks it settled, and those it named and couldn't (MAIL-44).
COVERED = " It also covers {ids}."
UNCOVERED = " Not settled: {ids}, which ended meanwhile or couldn't be written."

# MCP-6. A tool is registered under its function's name.
ANNOTATIONS: dict[str, ToolAnnotations] = {
    "send_message": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
    "cancel_task": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=True,
        open_world_hint=True,
    ),
}


@contextmanager
def refusals(taken: Callable[[], str | None] | None = None) -> Iterator[None]:
    """A hub refusal, as the tool error whose text the caller reads (MCP-9, MCP-22).

    A ``StoreConflict`` that outlasted the store's retries is a fixed text: the
    conflict's own names a key, so neither the error nor the log quotes it. Any other
    failure, a store or a queue that can't be reached included, is a fixed text that
    names at most its type: its own may name a host. Its traceback is logged,
    redacted.

    ``taken`` returns the id of the task the hub accepted, or None before then. With
    an id, the fixed text names it to poll; without one, it reads "try again". A
    ``ToolError`` raised inside, such as a nested ``refusals``', passes unchanged.

    Every text it raises is written in the request's prefix (GW-11): kubed-mcp 0.13
    writes a direct call's ``ToolError`` (GW-17) but no path A one, and the write is
    idempotent.
    """
    try:
        yield
    except HotlineError as refused:
        raise _refused(str(refused)) from None
    except StoreConflict:
        log.warning("a call was refused: the store stayed busy (StoreConflict)")
        task_id = taken() if taken is not None else None
        if task_id is not None:
            raise _refused(POLL_BUSY.format(task_id=task_id)) from None
        raise _refused(STORE_BUSY) from None
    except ToolError:
        raise
    except Exception as failed:  # noqa: BLE001 - its text may name a host (MCP-22)
        trace = redact("".join(traceback.format_exception(failed)))
        log.error("a call failed\n%s", trace.rstrip("\n"))
        kind = type(failed).__name__
        task_id = taken() if taken is not None else None
        if task_id is not None:
            if isinstance(failed, StoreUnavailable):
                raise _refused(POLL_DOWN.format(task_id=task_id)) from None
            raise _refused(POLL_FAILED.format(type=kind, task_id=task_id)) from None
        if isinstance(failed, StoreUnavailable):
            raise _refused(STORE_DOWN) from None
        raise _refused(FAILED.format(type=kind)) from None


def _refused(text: str) -> ToolError:
    """The tool error ``refusals`` raises, its addresses in the request's prefix."""
    return ToolError(hints.written(text))


def in_task(ctx: Context) -> bool:
    """True when the call runs as an MCP task, in the worker's execution of it."""
    return ctx.is_background_task


async def deliver(
    hub: Hub,
    caller: Caller,
    ctx: Context,
    request: SendRequest,
    *,
    wait_seconds: float | None,
    via: str,
    told: Callable[[dict[str, Answer]], None] | None = None,
) -> TaskView | types.InputRequiredResult:
    """``send_message``'s whole body, for any tool that sends: ``via`` is the tool's
    name, which the view tells the caller to answer an input with.

    As an MCP task (path A) it accepts under the carried id and runs the turn inline
    as ``mcp:<that id>``, waiting with no cap on a turn another runner holds, until
    the bus closes under the wait (the server stopping); it never queues one. Mail to
    an inbox runs no turn, a task behind its queue's head runs on Docket, and a turn
    gone to the background (BCK-32) runs nowhere: each is held until its task settles,
    with no ``wait_seconds``, and a cancel of that hold cancels the task (``_settled``,
    MCP-12). Mail that needs no answer never gets here: ``HotlineVisibility`` makes it
    path B, which returns it at once (MAIL-43). A task still working after it means the
    hub stopped. Called plainly
    (path B) it is ``Hub.send``, which returns a turn still working after
    ``wait_seconds`` with how to poll it, and the call reports progress every few
    seconds while it waits (MCP-14).

    Path A parks at an input (MCP-15): a task that ends in ``input_required`` is
    ``Hub.park``ed and the call returns ``forms.ask``'s form, which fastmcp-tasks
    holds as the MCP task's ``inputRequests``. ``tasks/update`` re-runs this body
    from the top: the leg reads the task from ``request_state``, accepts the form's
    answer under ``forms.answer_id`` and runs its turn, then parks again or ends.
    A resumed task's result is given to ``told`` with the inputs that answered the
    ask it resumed.

    A failure once the hub has accepted the request is a tool error naming the task
    to poll (``refusals``), never one inviting a second send.

    Whatever either path returns, a form included, is recorded as returned to the
    caller (``Hub.returned``, MAIL-34), so only an end no call returned is mailed to
    it. Path A records before it parks or builds its view: only its own cancel or a
    stop cuts it. Path B records last, once its view is built, and a cut after
    ``Hub.send`` returned records the task it accepted, so that end is mailed.

    Path A cancelled before its turn's claim, or on it, abandons the task
    (``Hub.abandon``, shielded), so it never holds its conversation until it expires.
    A resumed leg abandons only its own answer, by that answer's message id.

    Raises:
        ToolError: a refusal or a failure, with the text the caller reads.
    """
    # The ``to`` as given until path A's accept resolves it; path B's beat keeps it,
    # as its ``accepted`` is synchronous.
    shown = display(*address(request.to))
    seen: str | None = request.task_id
    # The task the hub accepted: ``seen`` is pre-filled before then on path A.
    taken: str | None = None
    # Its record as accepted: what path B records when its call is cut (MAIL-34).
    first: TaskRecord | None = None

    def beat() -> str:
        return f"{shown} ({seen or '…'}) working..."

    def accepted(record: TaskRecord) -> None:
        nonlocal seen, taken, first
        seen = taken = record.task_id
        first = record

    with refusals(lambda: taken):
        if in_task(ctx):
            # On stdio nothing is carried: one process redelivers nothing, so a new
            # id.
            request_id = carried_task() or new_id("tsk")
            runner = MCP_RUNNER + request_id
            parked_on = forms.resumed(ctx)
            seen = seen or (parked_on[0] if parked_on else None) or request_id
            # The heartbeat alone reports, with MCP-14's text: a backend's partial
            # message is the record's, never the MCP task's status, and adds no report.
            async with heartbeat(ctx, every=BEAT_EVERY, message=beat):
                if parked_on is not None:
                    record = await _resume(hub, caller, ctx, *parked_on, runner)
                    accepted(record)
                    shown = await _shown(hub, caller.tenant, record)
                else:
                    try:
                        a = await hub.accept(
                            caller.tenant,
                            caller.agent,
                            request,
                            task_id=request_id,
                            scope=caller.agents,
                            sender=caller.sender,
                        )
                        accepted(a.record)
                        # The beat names the agent as it is shown (MAIL-24).
                        shown = await _shown(hub, caller.tenant, a.record)
                        if not (a.mail or a.waits):
                            record = await hub.run_turn(
                                a.record.tenant,
                                a.record.task_id,
                                a.turn,
                                runner=runner,
                            )
                    except anyio.get_cancelled_exc_class():
                        # An answer's task is the one it names; a new task's is the
                        # carried id. A cancel after the claim is ``run_turn``'s own,
                        # and abandon then finds the task ended.
                        await _abandon(
                            hub,
                            caller.tenant,
                            request.task_id or request_id,
                            runner,
                            message_id_for(request_id),
                        )
                        raise
                    if a.mail or a.waits:
                        # Mail runs no turn, and a task behind its queue's head
                        # runs on Docket once it is the head (STA-18): a worker is
                        # never held for either, so this execution holds until the
                        # task settles (MCP-12). A cancel of the hold
                        # (``tasks/cancel``) cancels the task, shielded; mail's
                        # message stays in its box (MAIL-23).
                        settled = await _settled(
                            hub,
                            caller,
                            a.record,
                            mail_wait=(ctx.task_id or request_id) if a.mail else None,
                        )
                        if a.mail or settled.state in RUNNING:
                            return await _answer(
                                hub,
                                caller,
                                await _returning(hub, caller, settled),
                                via,
                                accepted=a,
                            )
                        record = settled  # settled: ``_waited`` returns it as it is
                record, stopped = await _waited(hub, caller, record)
                if not stopped and _pending(record):
                    # A turn gone to the background (BCK-32): its checks carry it,
                    # on any replica, so it is waited on as one behind its queue's
                    # head is, a resumed leg's too. Still working, the hub stopped.
                    record = await _settled(hub, caller, record)
                    stopped = record.state in RUNNING
                if stopped:
                    return await _answer(
                        hub, caller, await _returning(hub, caller, record), via
                    )
            # Parked or ended, the call returns this record (MAIL-34).
            await _returning(hub, caller, record)
            if await hub.park(caller.tenant, ctx.task_id or request_id, record):
                return forms.ask(record, await _shown(hub, caller.tenant, record))
            if parked_on is not None and told is not None:
                answers = forms.answers_of(record, parked_on[1])
                if answers:
                    told(answers)
            return await _view(hub, caller.tenant, record, via)
        sent: TaskRecord | None = None
        answer: Accepted | None = None

        def took(a: Accepted) -> None:
            nonlocal answer
            answer = a
            accepted(a.record)

        try:
            async with heartbeat(ctx, every=BEAT_EVERY, message=beat):
                sent = await hub.send(
                    caller.tenant,
                    caller.agent,
                    request,
                    wait=wait_seconds,
                    accepted=took,
                    scope=caller.agents,
                    sender=caller.sender,
                )
            view = await _answer(hub, caller, sent, via, accepted=answer)
        except anyio.get_cancelled_exc_class():
            # Cut after ``Hub.send`` returned: the caller saw none of it, so the
            # task it accepted is what it was given. A cut inside ``Hub.send`` is
            # its own to record.
            if sent is not None and first is not None:
                await hub.returned(caller.tenant, caller.agent, first)
            raise
        # Recorded last, with nothing awaited after it: a cut can't fall between.
        await _returning(hub, caller, sent)
        return view


async def _resume(
    hub: Hub, caller: Caller, ctx: Context, task_id: str, turn: int, runner: str
) -> TaskRecord:
    """A leg ``tasks/update`` re-ran (Decided 7): the parked task, with the form's
    answer to the ask at ``turn`` accepted and its turn run.

    The answer is what the task lists pending of it (``forms.answered``); with
    nothing to answer (a ``cancel``, or a task that ended) the task is returned as
    it is. The answer's id is ``forms.answer_id``: a leg run again finds its own
    answer's turn and runs it as ``runner``, whose claim makes that a no-op once it
    ran. Otherwise a task no longer waiting at ``turn`` (answered another way, or a
    stale leg of an earlier ask) is returned as it is, and one that is has the
    answer accepted and its turn run. A refusal because the task moved on since it
    was read returns it as it is now; one that still holds (a value its input
    doesn't take) is raised. Cancelled before the turn's claim, it abandons the
    answer.
    """
    record = await hub.get(caller.tenant, caller.agent, task_id)
    answers = forms.answered(ctx, record)
    if not answers:
        return record
    request_id = forms.answer_id(ctx.task_id or "", turn, answers)
    mine = turn_of(record, message_id_for(request_id))
    if mine is not None:  # this leg, run again: its answer is in
        return await _run_answer(hub, caller.tenant, task_id, mine, runner, request_id)
    if record.state != TaskState.INPUT_REQUIRED or record.turn != turn:
        return record
    answer = SendRequest(to=record.agent, task_id=task_id, inputs=answers)
    try:
        a = await hub.accept(
            caller.tenant,
            caller.agent,
            answer,
            task_id=request_id,
            scope=caller.agents,
        )
    except (InvalidRequest, TaskNotAcceptingInput):
        now = await hub.get(caller.tenant, caller.agent, task_id)
        still = now.state == TaskState.INPUT_REQUIRED and now.turn == turn
        if still and forms.answered(ctx, now) == answers:
            raise
        return now
    except anyio.get_cancelled_exc_class():
        await _abandon(hub, caller.tenant, task_id, runner, message_id_for(request_id))
        raise
    return await _run_answer(hub, caller.tenant, task_id, a.turn, runner, request_id)


async def _run_answer(
    hub: Hub, tenant: str, task_id: str, turn: int, runner: str, request_id: str
) -> TaskRecord:
    """``run_turn`` of a resumed leg's answer. Cancelled before the claim, it
    abandons that answer, by its message id."""
    try:
        return await hub.run_turn(tenant, task_id, turn, runner=runner)
    except anyio.get_cancelled_exc_class():
        await _abandon(hub, tenant, task_id, runner, message_id_for(request_id))
        raise


async def _settled(
    hub: Hub, caller: Caller, record: TaskRecord, *, mail_wait: str | None = None
) -> TaskRecord:
    """``Hub.hold``: a path A wait on a task no worker of this call runs (mail, one
    behind its queue's head, or one pending on its job), held until it settles (MCP-12,
    STA-19). A cancel of the hold (``tasks/cancel``) cancels the task, shielded
    (``Hub.withdraw``). ``mail_wait`` is the MCP task that waits for mail, noted so
    that its client polls it less often (MCP-44)."""
    try:
        if mail_wait is not None and record.state in RUNNING:
            await hub.mail_wait(record.tenant, mail_wait, record.task_id)
        return await hub.hold(record)
    except anyio.get_cancelled_exc_class():
        what = "a cancelled wait's task wasn't cancelled"
        with shielded(what, record.task_id):
            await hub.withdraw(record.tenant, caller.agent, record.task_id)
        raise


def _pending(record: TaskRecord) -> bool:
    """Whether ``record`` is working on a background job (BCK-32): no runner holds
    it."""
    return record.state == TaskState.WORKING and record.job is not None


async def _waited(
    hub: Hub, caller: Caller, record: TaskRecord
) -> tuple[TaskRecord, bool]:
    """``record`` once no runner works it: another runner holds the turn (a
    redelivery), so its end is waited for, never abandoned when cancelled: the turn
    is that runner's. A turn that goes to the background (``_pending``) is no
    runner's, and is returned to be waited on as such. True with the task as it is
    when the bus closed under the wait (the server stopping)."""
    while record.state == TaskState.WORKING and not _pending(record):
        try:
            record = await hub.wait(
                caller.tenant,
                caller.agent,
                record.task_id,
                after=record.version,
                timeout=hub.settings.max_wait,
            )
        except WatchStopped:
            log.warning(
                "task %s: the bus closed under a redelivered turn's wait; "
                "returning the task as it is",
                record.task_id,
            )
            return record, True
    return record, False


async def _returning(hub: Hub, caller: Caller, record: TaskRecord) -> TaskRecord:
    """``record``, recorded as what this call returns to its caller (``Hub.returned``,
    MAIL-34): its view is the one the caller gets."""
    await hub.returned(caller.tenant, caller.agent, record)
    return record


async def _shown(hub: Hub, tenant: str, record: TaskRecord) -> str:
    """The task's agent as it is shown (MAIL-24). Every view here follows a write,
    so a failed read shows the plain name (``Hub.shown``'s ``soft``)."""
    return (await hub.shown(tenant, record.agent, soft=True))[record.agent]


async def _view(
    hub: Hub, tenant: str, record: TaskRecord, via: str = "send_message"
) -> TaskView:
    """``record``'s view, its agent as it is shown (MAIL-24)."""
    return TaskView.of(record, agent=await _shown(hub, tenant, record), via=via)


async def _answer(
    hub: Hub,
    caller: Caller,
    record: TaskRecord,
    via: str,
    *,
    accepted: Accepted | None = None,
) -> TaskView:
    """The view of a send's task, which names how to poll one still running, or,
    when the send ``accepted`` answered it, the task it answered, its asker as shown
    and the others it covers (MCP-11, MAIL-24, MAIL-44). An answered task is
    completed, so never both. Its ``message`` is left out: the answerer wrote it."""
    view = await _view(hub, caller.tenant, record, via)
    if accepted is not None and accepted.answered and record.state not in RUNNING:
        shown = await hub.shown(caller.tenant, record.caller, soft=True)
        text = ANSWERED_MAIL.format(task_id=record.task_id, asker=shown[record.caller])
        for ids, said in (
            (accepted.covered, COVERED),
            (accepted.uncovered, UNCOVERED),
        ):
            if ids:
                text += said.format(ids=", ".join(f"'{i}'" for i in ids))
        return view.model_copy(update={"message": None, "status_message": text})
    return hints.still_working(view, needs_answer=record.needs_answer)


async def _abandon(
    hub: Hub, tenant: str, task_id: str, runner: str, message_id: str
) -> None:
    """``Hub.abandon``, shielded and best effort: a failure is logged, redacted, and
    never replaces the cancellation that called it."""
    what = "a cancelled call's task wasn't abandoned"
    with shielded(what, task_id):
        try:
            await hub.abandon(tenant, task_id, runner, message_id=message_id)
        except Exception as failed:  # noqa: BLE001 - the cancellation goes on regardless
            trace = redact("".join(traceback.format_exception(failed)))
            log.warning("task %s: %s\n%s", task_id, what, trace.rstrip("\n"))


async def via_of(hub: Hub, caller: Caller, to: str) -> str:
    """The tool a task result tells the model to answer an input with (MCP-11).

    In the ``agents`` mode, the tool of the selected agent ``to`` names: the one the
    model sees, even when it sent by name. ``to`` is an address as shown, an inbox's
    full address (MAIL-25) or an identity. Otherwise, and for an agent with no tool,
    ``send_message``. Derived on every call, never stored.
    """
    if caller.tools != "agents":
        return "send_message"
    wanted = canonical(to)
    for chosen in await hub.directory.select(caller.tenant, caller.agents):
        card = chosen.card
        if wanted in (chosen.to, card.inbox, f"{card.namespace}/{card.name}"):
            return chosen.tool
    return "send_message"


async def send_message(
    hub: Inject[Hub],
    ctx: Context,
    to: Annotated[
        str,
        Field(
            # Named with no address: kubed-mcp writes no input-schema description
            # behind a gateway, so the tool's description names the directory.
            description="The agent's address, <namespace>/<name> as the directory "
            "lists it (a bare name means default/<name>), or the `from` of a message "
            "in your inbox."
        ),
    ],
    message: Annotated[
        str | None,
        Field(
            description="The text to send. Required unless task_id is given. On a "
            "task waiting on input, the reason sent with a false approval, or with no "
            "inputs the answer to every pending input."
        ),
    ] = None,
    context_id: Annotated[
        str | None,
        Field(
            description="Continue a conversation you started: the context_id an "
            "earlier send to the same agent returned. Omit to start a new one."
        ),
    ] = None,
    task_id: Annotated[
        str | None,
        Field(
            description="The task this answers: one of yours waiting on input, or a "
            "message in your inbox, by its task_id. Omit it to send a new message, "
            "even to an agent whose message to you is still open."
        ),
    ] = None,
    inputs: Annotated[
        dict[str, StrictBool | StrictStr] | None,
        Field(
            description="Answers to a task's pending inputs, by input_id: true or "
            "false for an approval, an option or text for a question. Only with "
            "task_id."
        ),
    ] = None,
    needs_answer: Annotated[
        StrictBool,
        Field(
            description="false for mail that needs no answer: the call returns at once "
            "and the task completes when it is read. Inboxes only."
        ),
    ] = True,
    also_answers: Annotated[
        list[str] | None,
        Field(
            description="With task_id: the task_ids of other messages from the same "
            "sender that this message answers too."
        ),
    ] = None,
    wait_seconds: Annotated[
        float | None,
        Field(
            ge=0,
            description="How long to wait for the agent's message before returning a "
            "task that is still working. As an MCP task the call holds until the "
            "task settles instead. Defaults to the server's.",
        ),
    ] = None,
) -> ToolResult | types.InputRequiredResult:
    """Send a message to an agent and get its message. The agents you can reach are
    in a2a://agents/_index.md. A send that takes longer than the wait comes back as a
    task still working: read a2a://tasks/<task_id>?wait=30, never resend. A state of
    input_required lists pending_inputs: reply with task_id and inputs. The result ends
    with links to what to read next."""
    with refusals():
        caller = await hub.directory.own(caller_of())
        via = await via_of(hub, caller, to)
        request = SendRequest(
            to=to,
            message=message,
            context_id=context_id,
            task_id=task_id,
            inputs=inputs,
            needs_answer=needs_answer,
            also_answers=also_answers or [],
        )
        answered: list[dict[str, Answer]] = []
        view = await deliver(
            hub,
            caller,
            ctx,
            request,
            wait_seconds=wait_seconds,
            via=via,
            told=answered.append,
        )
    if isinstance(view, types.InputRequiredResult):
        return view  # path A parked: fastmcp-tasks asks the form (MCP-15)
    said = [types.TextContent(type="text", text=forms.said(a)) for a in answered]
    # Mail that needs no answer leaves nothing to read next (MAIL-43).
    links = await hints.links(view) if needs_answer else []
    return hints.result(view, [*said, *links])


async def cancel_task(
    hub: Inject[Hub],
    task_id: Annotated[
        str,
        Field(description="The task to cancel: a task_id a send returned."),
    ],
) -> ToolResult:
    """Cancel one of your tasks."""
    with refusals():
        caller = await hub.directory.own(caller_of())
        # Whichever agent it is with (MCP-8): ``Hub.cancel``'s refusals, such as
        # ``Task '<id>' not found.`` or one already ended, pass to ``refusals``.
        record = await hub.cancel(caller.tenant, caller.agent, task_id)
        view = await _view(hub, caller.tenant, record)
    return hints.result(view, await hints.links(view))


TOOLS = (send_message, cancel_task)


def _hub_settings(mcp: QuickMCP) -> HubSettings:
    """The loaded ``hub`` section, read from the server's config: the instance that
    won its key, as ``HubComponent`` is given it."""
    return cast(HubSettings, getattr(mcp.config, "hub"))  # noqa: B009 - a section key


def register(mcp: QuickMCP) -> None:
    """The tools. ``send_message`` may run as an MCP task (MCP-12), and tells a
    tasks client to poll every ``hub.poll_interval`` seconds, until ``TaskPolls``
    slows a wait for mail (MCP-44). Each returns a
    ``ToolResult``, so its output schema is given: the view's (MCP-11)."""
    poll = timedelta(seconds=_hub_settings(mcp).poll_interval)
    for tool in TOOLS:
        task = None
        if tool is send_message:
            task = TaskConfig(mode="optional", poll_interval=poll)
        mcp.tool(
            tool,
            annotations=ANNOTATIONS[tool.__name__],
            task=task,
            output_schema=TaskView.model_json_schema(mode="serialization"),
        )
