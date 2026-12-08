"""The four tools. Each is its arguments, a call on the hub, and a view of the
answer: no rule lives here.

A tool has no identity argument: the caller is ``Inject[Caller]`` (MCP-2), except in
``send_message``, which reads ``caller_of()`` in its body because, as an MCP task, its
body runs on the Docket worker, outside any call, where kubed-mcp resolves only what
lives until shutdown, and ``Caller`` is built per call. ``caller_of()`` there reads the
caller the carry snapshotted (MCP-16).

The input schema is the function's own parameters, so a description or a bound
changed here changes ``tools/list``, the wiki's Tools page and nothing else.

``send_message`` runs one of two ways (MCP-12, MCP-13). Called as an MCP task, its
execution is the turn's runner: it accepts and runs the turn inline, and queues
nothing (path A, QUE-10). Called plainly, it accepts, queues the turn on Docket and
waits up to ``wait_seconds`` (path B).
"""

from __future__ import annotations

import logging
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import timedelta
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast

import anyio
from kubed.mcp import Context, Inject, ToolError, ToolResult
from kubed.mcp.protocol import TaskConfig, ToolAnnotations
from kubed.mcp.store import StoreConflict, StoreUnavailable
from kubed.mcp.tasks import heartbeat
from pydantic import Field

from ..backends.sanitize import redact
from ..caller import Caller, caller_of, carried_task, member_of
from ..config import HubSettings, address, display
from ..domain import (
    Decision,
    HotlineError,
    SendRequest,
    Taken,
    TaskRecord,
    TaskState,
    WatchStopped,
    new_id,
)
from ..hub import Hub, Mail
from ..hub.hub import MCP_RUNNER, message_id_for
from ..views import AgentList, AgentView, TaskView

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
POLL_BUSY = "Hotline's store is busy; poll get_task(task_id='{task_id}')."
POLL_DOWN = "Hotline's store can't be reached; poll get_task(task_id='{task_id}')."
POLL_FAILED = (
    "Hotline couldn't finish the call ({type}); poll get_task(task_id='{task_id}')."
)

# MCP-13: a path B send that took longer than the wait.
STILL_WORKING = (
    "Still working; call get_task(task_id='{task_id}') to poll for completion."
)

# MCP-6. A tool is registered under its function's name.
ANNOTATIONS: dict[str, ToolAnnotations] = {
    "list_agents": ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    "send_message": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=True,
    ),
    "get_task": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    ),
    "check_inbox": ToolAnnotations(
        read_only_hint=False,
        destructive_hint=False,
        idempotent_hint=False,
        open_world_hint=False,
    ),
}

# MBR-7: the refusal of a call that carries no member headers.
NEEDS_MEMBER = (
    "check_inbox needs the Hotline-Member-Key and Hotline-Member-Token headers."
)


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
    """
    try:
        yield
    except HotlineError as refused:
        raise ToolError(str(refused)) from None
    except StoreConflict:
        log.warning("a call was refused: the store stayed busy (StoreConflict)")
        task_id = taken() if taken is not None else None
        if task_id is not None:
            raise ToolError(POLL_BUSY.format(task_id=task_id)) from None
        raise ToolError(STORE_BUSY) from None
    except ToolError:
        raise
    except Exception as failed:  # noqa: BLE001 - its text may name a host (MCP-22)
        trace = redact("".join(traceback.format_exception(failed)))
        log.error("a call failed\n%s", trace.rstrip("\n"))
        kind = type(failed).__name__
        task_id = taken() if taken is not None else None
        if task_id is not None:
            if isinstance(failed, StoreUnavailable):
                raise ToolError(POLL_DOWN.format(task_id=task_id)) from None
            raise ToolError(POLL_FAILED.format(type=kind, task_id=task_id)) from None
        if isinstance(failed, StoreUnavailable):
            raise ToolError(STORE_DOWN) from None
        raise ToolError(FAILED.format(type=kind)) from None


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
) -> TaskView:
    """``send_message``'s whole body, for any tool that sends: ``via`` is the tool's
    name, which the view tells the caller to answer an approval with.

    As an MCP task (path A) it accepts under the carried id and runs the turn inline
    as ``mcp:<that id>``, waiting with no cap on a turn another runner holds, until
    the bus closes under the wait (the server stopping); it never queues one. Mail to
    a member runs no turn: it waits up to ``wait_seconds``, as path B does. Called
    plainly (path B) it is ``Hub.send``. Either way a turn still working after the
    wait comes back with how to poll it, and the call reports progress every few
    seconds while it waits (MCP-14).

    A failure once the hub has accepted the request is a tool error naming the task
    to poll (``refusals``), never one inviting a second send.

    Path A cancelled before its turn's claim, or on it, abandons the task
    (``Hub.abandon``, shielded), so it never holds its conversation until it expires.

    Raises:
        ToolError: a refusal or a failure, with the text the caller reads.
    """
    shown = display(*address(request.to))
    seen: str | None = request.task_id
    # The task the hub accepted: ``seen`` is pre-filled before then on path A.
    taken: str | None = None

    def beat() -> str:
        return f"{shown} ({seen or '…'}) working..."

    def accepted(record: TaskRecord) -> None:
        nonlocal seen, taken
        seen = taken = record.task_id

    with refusals(lambda: taken):
        if in_task(ctx):
            # On stdio nothing is carried: one process redelivers nothing, so a new
            # id.
            request_id = carried_task() or new_id("tsk")
            runner = MCP_RUNNER + request_id
            seen = seen or request_id
            # The heartbeat alone reports, with MCP-14's text: a backend's partial
            # message is the record's, never the MCP task's status, and adds no report.
            async with heartbeat(ctx, every=BEAT_EVERY, message=beat):
                try:
                    a = await hub.accept(
                        caller.tenant,
                        caller.agent,
                        request,
                        task_id=request_id,
                        scope=caller.agents,
                        bound=caller.bound,
                    )
                    accepted(a.record)
                    if not a.mail:
                        record = await hub.run_turn(
                            a.record.tenant, a.record.task_id, a.turn, runner=runner
                        )
                except anyio.get_cancelled_exc_class():
                    # An answer's task is the one it names; a new task's is the
                    # carried id. A cancel after the claim is ``run_turn``'s own, and
                    # abandon then finds the task ended.
                    with anyio.CancelScope(shield=True):
                        await _abandon(
                            hub,
                            caller.tenant,
                            request.task_id or request_id,
                            runner,
                            message_id_for(request_id),
                        )
                    raise
                if a.mail:
                    # Mail runs no turn, and a worker is never held for an
                    # unanswered one: the wait is bounded, as path B's is. A
                    # hang-up ends only the wait: the message stays in its box.
                    return _answer(await hub.settle(a.record, wait_seconds), via)
                # Another runner holds the turn (a redelivery): wait for its end.
                # Not abandoned when cancelled: the turn is that runner's.
                while record.state == TaskState.WORKING:
                    try:
                        record = await hub.wait(
                            caller.tenant,
                            caller.agent,
                            record.task_id,
                            after=record.version,
                            timeout=hub.settings.max_wait,
                        )
                    except WatchStopped:
                        # The server is stopping: the task to poll, as it is.
                        log.warning(
                            "task %s: the bus closed under a redelivered turn's "
                            "wait; returning the task as it is",
                            record.task_id,
                        )
                        return _answer(record, via)
            return TaskView.of(record, via=via)
        async with heartbeat(ctx, every=BEAT_EVERY, message=beat):
            record = await hub.send(
                caller.tenant,
                caller.agent,
                request,
                wait=wait_seconds,
                accepted=accepted,
                scope=caller.agents,
                bound=caller.bound,
            )
    return _answer(record, via)


def _answer(record: TaskRecord, via: str) -> TaskView:
    """The view of a send's task, which names how to poll one still running."""
    view = TaskView.of(record, via=via)
    if record.state in (TaskState.SUBMITTED, TaskState.WORKING):
        return view.model_copy(
            update={"status_message": STILL_WORKING.format(task_id=record.task_id)}
        )
    return view


async def _abandon(
    hub: Hub, tenant: str, task_id: str, runner: str, message_id: str
) -> None:
    """``Hub.abandon``, best effort: a failure is logged, redacted, and never
    replaces the cancellation that called it."""
    try:
        await hub.abandon(tenant, task_id, runner, message_id=message_id)
    except Exception as failed:  # noqa: BLE001 - the cancellation goes on regardless
        trace = redact("".join(traceback.format_exception(failed)))
        log.warning(
            "task %s: a cancelled call's task wasn't abandoned\n%s",
            task_id,
            trace.rstrip("\n"),
        )


async def via_of(hub: Hub, caller: Caller, to: str) -> str:
    """The tool a task result tells the model to answer an approval with (MCP-11).

    In the ``agents`` mode, the tool of the selected agent ``to`` names: the one the
    model sees, even when it sent by name. Otherwise, and for an agent with no tool,
    ``send_message``. Derived on every call, never stored.
    """
    if caller.tools != "agents":
        return "send_message"
    wanted = address(to)
    for chosen in await hub.directory.select(caller.tenant, caller.agents):
        if (chosen.card.namespace, chosen.card.name) == wanted:
            return chosen.tool
    return "send_message"


async def list_agents(
    hub: Inject[Hub],
    caller: Inject[Caller],
    status: Annotated[
        Literal["online", "busy", "offline", "all"],
        Field(description="Which agents to list, by status."),
    ] = "online",
    kind: Annotated[
        str | None,
        Field(description="Only agents of this kind, such as openai_responses."),
    ] = None,
) -> AgentList:
    """List the agents you can send a message to, each with its name, what it is for
    and whether it is online. Pass `<namespace>/<name>` as `to` in send_message; a bare
    name means `default/<name>`."""
    with refusals():
        cards = await hub.directory.cards(
            caller.tenant, status=status, kind=kind, scope=caller.agents
        )
    return AgentList(agents=[AgentView.of(card) for card in cards])


async def send_message(
    hub: Inject[Hub],
    ctx: Context,
    to: Annotated[
        str,
        Field(
            description="The agent's address, <namespace>/<name> from list_agents (a "
            "bare name means default/<name>), or the `from` of a message you took "
            "with check_inbox."
        ),
    ],
    message: Annotated[
        str | None,
        Field(
            description="The text to send. Required unless decision is given; with "
            "a decision, the reason given to the agent."
        ),
    ] = None,
    context_id: Annotated[
        str | None,
        Field(
            description="Continue this conversation: the context_id an earlier message "
            "from the same agent returned. Omit to start a new one."
        ),
    ] = None,
    task_id: Annotated[
        str | None,
        Field(description="The task a decision answers. Only with decision."),
    ] = None,
    decision: Annotated[
        Decision | None,
        Field(description="Answer a task that is waiting for approval."),
    ] = None,
    input_id: Annotated[
        str | None,
        Field(
            description="Which pending input the decision answers. Needed only when "
            "the task has more than one."
        ),
    ] = None,
    wait_seconds: Annotated[
        float | None,
        Field(
            ge=0,
            description="How long to wait for the agent's message before returning a "
            "task that is still working. Defaults to the server's.",
        ),
    ] = None,
) -> TaskView:
    """Send a message to an agent and get its message, or answer an approval it asked
    for. A send that takes longer than the wait comes back as a task still working:
    poll it with get_task. A state of input_required lists pending_inputs to answer
    with another send_message carrying task_id and decision."""
    request = SendRequest(
        to=to,
        message=message,
        context_id=context_id,
        task_id=task_id,
        decision=decision,
        input_id=input_id,
    )
    with refusals():
        caller = caller_of()
        via = await via_of(hub, caller, to)
        return await deliver(
            hub, caller, ctx, request, wait_seconds=wait_seconds, via=via
        )


async def get_task(
    hub: Inject[Hub],
    caller: Inject[Caller],
    ctx: Context,
    task_id: Annotated[str, Field(description="The task_id send_message returned.")],
    wait_seconds: Annotated[
        float,
        Field(ge=0, description="Wait up to this long for the task to change."),
    ] = 0,
    cancel: Annotated[
        bool, Field(description="Cancel the task, then return it.")
    ] = False,
) -> TaskView:
    """Read a task send_message left working, optionally waiting for it to change,
    or cancel it."""
    with refusals():
        if cancel:
            record = await hub.cancel(caller.tenant, caller.agent, task_id)
        else:
            record = await hub.get(caller.tenant, caller.agent, task_id)
            if wait_seconds:
                # After the version read here, so a change in between is not missed.
                # The bus closing (the server stopping) leaves the task as read, as
                # a wait that runs out does.
                with suppress(WatchStopped):
                    record = await hub.wait(
                        caller.tenant,
                        caller.agent,
                        task_id,
                        after=record.version,
                        timeout=hub.clamp_wait(wait_seconds),
                    )
        via = await via_of(hub, caller, record.agent)
    return TaskView.of(record, via=via)


async def check_inbox(
    mail: Inject[Mail],
    caller: Inject[Caller],
    count: Annotated[
        int, Field(ge=1, le=100, description="At most this many messages.")
    ] = 10,
    wait_seconds: Annotated[
        float,
        Field(
            ge=0,
            description="Wait up to this long when the inbox is empty; capped by the "
            "server.",
        ),
    ] = 0,
) -> Taken:
    """Take the messages waiting in your inbox, and acknowledge them in the same call:
    a second call returns only newer mail. Answer a message with
    send_message(to=<its from>, message=...); don't pass task_id. Your member key and
    token come from the connection's headers, never from arguments."""
    # The member's own headers, read here and handed straight to Mail: the token is in
    # no argument, no Caller and no log (MBR-7).
    key, token = member_of()
    if key is None or token is None:
        raise ToolError(NEEDS_MEMBER)
    with refusals():
        got = await mail.take(caller.tenant, key, token, count=count, wait=wait_seconds)
        # By alias, as the take route answers: a message's sender is `from`. Built
        # before the ack, so a failure here leaves the mail for a retake.
        taken = Taken(messages=got).model_dump(mode="json", by_alias=True)  # type: ignore[arg-type]
        if got:
            await mail.ack(
                caller.tenant, key, token, [message["id"] for message in got]
            )
    return ToolResult(structured_content=taken)  # type: ignore[return-value]


TOOLS = (list_agents, send_message, get_task, check_inbox)


def _hub_settings(mcp: QuickMCP) -> HubSettings:
    """The loaded ``hub`` section, read from the server's config: the instance that
    won its key, as ``HubComponent`` is given it."""
    return cast(HubSettings, getattr(mcp.config, "hub"))  # noqa: B009 - a section key


def register(mcp: QuickMCP) -> None:
    """The tools. ``send_message`` may run as an MCP task (MCP-12), and tells a
    tasks client to poll every ``hub.poll_interval`` seconds."""
    poll = timedelta(seconds=_hub_settings(mcp).poll_interval)
    for tool in TOOLS:
        task = (
            TaskConfig(mode="optional", poll_interval=poll)
            if tool is send_message
            else None
        )
        extra: dict[str, Any] = {}
        if tool is check_inbox:
            # FastMCP derives a schema by field name (`from_`); the answer carries
            # the alias, as the take route's does.
            extra["output_schema"] = Taken.model_json_schema(
                by_alias=True, mode="serialization"
            )
        mcp.tool(tool, annotations=ANNOTATIONS[tool.__name__], task=task, **extra)
