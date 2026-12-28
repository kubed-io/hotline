"""The A2A methods, over the hub: wire in, wire out (A2A-5 to A2A-15).

``METHODS`` is the whole served surface: a method's name, the model its ``params``
validate as, and the ``A2A`` method that answers it. A name in ``NO_PUSH`` is
answered ``-32003``, one in ``UNSUPPORTED`` ``-32004``, and any other ``-32601``
(A2A-15). There are no 0.3 aliases (A2A-4).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from typing import NamedTuple

from pydantic import BaseModel, ValidationError

from ..caller import Caller
from ..config import A2ASettings, canonical
from ..domain import (
    EVERY,
    TERMINAL_STATES,
    InvalidRequest,
    Selection,
    SendRequest,
    TaskQuery,
    TaskRecord,
    UnknownAgent,
    WatchStopped,
)
from ..hub import Accepted, Hub
from ..hub.records import SETTLED
from ..names import package_version
from . import wire
from .errors import (
    INTERNAL_ERROR,
    POLL_STOPPED,
    UNSUPPORTED_OPERATION,
    A2AError,
    invalid_params,
    refusals,
)
from .mapping import (
    artifact_of,
    card_of,
    catalog_of,
    state_of,
    task_of,
    task_status_of,
)

# ListTasks' pageSize: its default, and the most it may be (A2A-13).
PAGE_SIZE = 50
MAX_PAGE_SIZE = 100

log = logging.getLogger(__name__)

# SendMessage's refusals of the message it reads (A2A-9).
NOT_A_USER = "message.role must be ROLE_USER."
ONLY_TEXT_AND_INPUTS = "SendMessage reads text parts and one inputs data part."
ONE_INPUTS = "SendMessage takes one inputs data part."

# A stream's longest silence, in seconds: then it sends a keep-alive (A2A-10).
KEEPALIVE = 15.0
# SubscribeToTask's refusal of a task that will never change again (A2A-11).
SETTLED_TASK = "Task '{task_id}' is {state}; read it with GetTask."


def _history(history_length: int | None) -> int | None:
    """``historyLength``, refused before the hub is called when negative."""
    if history_length is not None and history_length < 0:
        raise InvalidRequest("historyLength must be 0 or more.")
    return history_length


def request_of(agent: str, params: wire.SendMessageRequest) -> SendRequest:
    """SendMessage's message as the hub's ``SendRequest`` to ``agent`` (A2A-9).

    Its text parts, joined with newlines, are the message. A data part holding an
    object with ``inputs`` answers the task's pending inputs by ``inputId``, and the
    text is the reason; without one, a reply answers every pending input (MCP-35).
    An empty ``contextId`` or ``taskId`` is unset, as in A2A's protobuf.
    ``messageId`` is read and ignored: the hub mints the stored message's id.

    Raises:
        InvalidRequest: the role isn't ``ROLE_USER``, a part is neither text nor an
            inputs part, a second inputs part, or one that isn't valid.
    """
    message = params.message
    if message.role != "ROLE_USER":
        raise InvalidRequest(NOT_A_USER)
    texts: list[str] = []
    inputs: wire.Inputs | None = None
    for i, part in enumerate(message.parts):
        if part.text is not None and part.data is None:
            texts.append(part.text)
        elif (
            part.text is None and isinstance(part.data, dict) and "inputs" in part.data
        ):
            if inputs is not None:
                raise InvalidRequest(ONE_INPUTS)
            try:
                inputs = wire.Inputs.model_validate(part.data)
            except ValidationError as invalid:
                where = ("message", "parts", i, "data")
                raise InvalidRequest(invalid_params(invalid, under=where)) from None
        else:
            raise InvalidRequest(ONLY_TEXT_AND_INPUTS)
    return SendRequest(
        to=agent,
        message="\n".join(texts) or None,
        context_id=message.context_id or None,
        task_id=message.task_id or None,
        inputs=None if inputs is None else dict(inputs.inputs),
    )


def _shown(record: TaskRecord) -> tuple:
    """What a status update shows: a change to any of it is one."""
    return (
        record.state,
        record.status_message,
        [pending.input_id for pending in record.pending_inputs],
    )


async def frames(
    hub: Hub,
    caller: Caller,
    agent: str,
    record: TaskRecord,
    *,
    history_length: int | None = None,
    shown: Callable[[TaskRecord], None] | None = None,
) -> AsyncIterator[wire.StreamResponse | None]:
    """The task as ``record`` holds it, then each change to it, read from its record:
    a new artifact, then a new status. ``history_length`` trims the first ``task``
    frame's history as ``task_of`` does; an update carries none. Ends after a terminal
    or ``input_required`` status. A None is a keep-alive: nothing changed for
    ``KEEPALIVE`` seconds. ``shown`` is called with each record whose state a frame
    shows, just before that frame: the first ``task`` frame's and each status
    update's, never an artifact's, which shows no state.

    Nothing here writes: a client that stops reading ends only its stream.

    Raises:
        TaskNotFound: the task expired, or is no longer this caller's.
        A2AError: the bus closed under the wait (the server stopping), so no change
            would reach the stream again: ``POLL_STOPPED`` names the task to poll.
    """
    if shown is not None:
        shown(record)
    yield wire.StreamResponse(task=task_of(record, history_length=history_length))
    while record.state not in SETTLED:
        try:
            woken = await hub.wait(
                caller.tenant,
                caller.agent,
                record.task_id,
                after=record.version,
                timeout=KEEPALIVE,
                agent=agent,
            )
        except WatchStopped:
            log.warning(
                "task %s: the bus closed under a stream; ending it", record.task_id
            )
            text = POLL_STOPPED.format(task_id=record.task_id)
            raise A2AError(INTERNAL_ERROR, text) from None
        if woken.version == record.version:
            yield None
            continue
        for artifact in woken.artifacts[len(record.artifacts) :]:
            yield wire.StreamResponse(
                artifact_update=wire.TaskArtifactUpdateEvent(
                    task_id=woken.task_id,
                    context_id=woken.context_id,
                    artifact=artifact_of(artifact),
                    append=False,
                    last_chunk=True,
                )
            )
        if _shown(woken) != _shown(record):
            if shown is not None:
                shown(woken)
            yield wire.StreamResponse(
                status_update=wire.TaskStatusUpdateEvent(
                    task_id=woken.task_id,
                    context_id=woken.context_id,
                    status=task_status_of(woken),
                )
            )
        record = woken


class Method(NamedTuple):
    params: type[BaseModel]
    handler: str
    streams: bool = False


METHODS: dict[str, Method] = {
    "SendMessage": Method(wire.SendMessageRequest, "send_message"),
    "SendStreamingMessage": Method(
        wire.SendMessageRequest, "send_streaming_message", streams=True
    ),
    "GetTask": Method(wire.GetTaskRequest, "get_task"),
    "ListTasks": Method(wire.ListTasksRequest, "list_tasks"),
    "CancelTask": Method(wire.CancelTaskRequest, "cancel_task"),
    "SubscribeToTask": Method(
        wire.SubscribeToTaskRequest, "subscribe_to_task", streams=True
    ),
}

NO_PUSH = frozenset(
    {
        "CreateTaskPushNotificationConfig",
        "GetTaskPushNotificationConfig",
        "ListTaskPushNotificationConfigs",
        "DeleteTaskPushNotificationConfig",
    }
)
UNSUPPORTED = frozenset({"GetExtendedAgentCard"})


class A2A:
    """Every method takes the agent the URL named and the request's caller."""

    def __init__(self, hub: Hub, settings: A2ASettings) -> None:
        self._hub = hub
        self.settings = settings

    async def card(
        self,
        tenant: str,
        agent: str,
        *,
        base_url: str,
        scope: Selection = EVERY,
        caller: str | None = None,
    ) -> wire.AgentCard:
        """The card of the agent at the address ``agent`` in ``tenant``, its interface
        under ``base_url``; outside ``default`` it declares the tenant (A2A-5). An
        inbox's is served whether or not it is live (A2A-18). ``agent`` may be a full
        address; a shared plain name is the inbox of ``caller``'s (an identity)
        subject, when it settles it (MAIL-25). Discovery reads no ``accepts``.

        Raises:
            UnknownAgent: no such agent, none in ``scope``, or a shared plain name
                ``caller`` doesn't settle.
            AgentOffline: the agent is disabled.
        """
        directory = self._hub.directory
        card = directory.online(
            await directory.card(tenant, agent, scope=scope, caller=caller)
        )
        return card_of(
            card, base_url=base_url, version=package_version(), tenant=tenant
        )

    async def catalog(self, tenant: str, *, base_url: str) -> wire.AiCatalog:
        """The AI Catalog of ``tenant`` (A2A-24): the configured agents whose card
        ``card`` serves, so every one but an offline one, in config order. It is the
        one place the catalog's agents are chosen."""
        cards = await self._hub.directory.cards(
            tenant, status="all", inboxes=False, live=False
        )
        served = [card for card in cards if card.status != "offline"]
        return catalog_of(served, base_url=base_url, tenant=tenant)

    async def default_agent(self, tenant: str) -> str | None:
        """The canonical address of ``a2a.default_agent`` when ``tenant`` has it, or of
        the sole configured agent of ``tenant`` whatever its status, or None (A2A-6)."""
        cards = await self._hub.directory.cards(
            tenant, status="all", inboxes=False, live=False
        )
        if self.settings.default_agent is not None:
            chosen = canonical(self.settings.default_agent)
            held = {canonical(f"{c.namespace}/{c.name}") for c in cards}
            return chosen if chosen in held else None
        if len(cards) != 1:
            return None
        return canonical(f"{cards[0].namespace}/{cards[0].name}")

    async def send_message(
        self, agent: str, caller: Caller, params: wire.SendMessageRequest
    ) -> wire.SendMessageResponse:
        """The task, once it is terminal or waiting on an input, or as it is after
        ``hub.max_wait``; with ``configuration.returnImmediately``, as the hub read it
        once the turn was queued, which may already be settled (A2A-9). Mail to an
        inbox that isn't live is returned at once, ``submitted`` (A2A-18).

        A failure once the hub accepted the send names the task to poll with
        GetTask, never "try again", which would start a second one. The task returned
        is recorded as returned to the caller (``Hub.returned``, MAIL-34).

        Raises:
            InvalidRequest: as ``request_of``, or a negative ``historyLength``.
            A2AError: the hub's refusal or failure, as ``refusals`` maps it.
        """
        configuration = params.configuration or wire.SendMessageConfiguration()
        history_length = _history(configuration.history_length)
        request = request_of(agent, params)
        wait = 0 if configuration.return_immediately else self._hub.settings.max_wait
        taken: str | None = None

        def accepted(a: Accepted) -> None:
            nonlocal taken
            taken = a.record.task_id

        with refusals(lambda: taken):
            record = await self._hub.send(
                caller.tenant,
                caller.agent,
                request,
                wait=wait,
                accepted=accepted,
                early=True,
                sender=caller.sender,
            )
        await self._hub.returned(caller.tenant, caller.agent, record)
        return wire.SendMessageResponse(
            task=task_of(record, history_length=history_length)
        )

    async def send_streaming_message(
        self, agent: str, caller: Caller, params: wire.SendMessageRequest
    ) -> AsyncIterator[wire.StreamResponse | None]:
        """The task as the hub read it once the turn was queued, then its updates,
        closing after a terminal or interrupted state (A2A-10). The turn may already
        have settled by that read: the stream is then that one task. The turn runs as
        Docket work: a client that hangs up ends only the stream.

        A failure once the hub accepted the send names the task to poll with
        GetTask, as ``send_message``'s does.

        ``configuration.historyLength`` trims the first ``task`` frame's history, as
        ``send_message``'s; the updates carry none.

        The last record a frame showed is recorded as returned to the caller when the
        stream ends, however it ends (``Hub.returned``, MAIL-34): a client that hung
        up was given that much.

        Raises:
            InvalidRequest: as ``request_of``, or a negative ``historyLength``.
            A2AError: the hub's refusal or failure, as ``refusals`` maps it.
        """
        configuration = params.configuration or wire.SendMessageConfiguration()
        history_length = _history(configuration.history_length)
        request = request_of(agent, params)
        taken: str | None = None

        def accepted(a: Accepted) -> None:
            nonlocal taken
            taken = a.record.task_id

        given: list[TaskRecord] = []

        def shown(record: TaskRecord) -> None:
            given[:] = [record]

        try:
            with refusals(lambda: taken):
                record = await self._hub.send(
                    caller.tenant,
                    caller.agent,
                    request,
                    wait=0,
                    accepted=accepted,
                    sender=caller.sender,
                )
                # The task's own agent: an inbox's identity, not the route's text.
                first = frames(
                    self._hub,
                    caller,
                    record.agent,
                    record,
                    history_length=history_length,
                    shown=shown,
                )
                async with aclosing(first) as stream:
                    async for frame in stream:
                        yield frame
        finally:
            # What the client was given, even when it hung up (MAIL-34).
            if given:
                await self._hub.returned(caller.tenant, caller.agent, given[-1])

    async def _routed(self, agent: str, caller: Caller) -> str:
        """The address a task on the endpoint of ``agent`` holds: an inbox's identity
        (MAIL-25, resolved for ``caller``), else ``agent`` canonical; a name that
        resolves to none is left as it is, so its task is not found."""
        try:
            return await self._hub.directory.resolve(
                caller.tenant, agent, caller=caller.agent
            )
        except UnknownAgent:
            return canonical(agent)

    async def get_task(
        self, agent: str, caller: Caller, params: wire.GetTaskRequest
    ) -> wire.Task:
        """The caller's task on this agent's endpoint (A2A-12).

        Raises:
            InvalidRequest: ``historyLength`` is negative.
            TaskNotFound: no such task, or it is another caller's or agent's.
        """
        history_length = _history(params.history_length)
        record = await self._hub.get(
            caller.tenant,
            caller.agent,
            params.id,
            agent=await self._routed(agent, caller),
        )
        return task_of(record, history_length=history_length)

    async def list_tasks(
        self, agent: str, caller: Caller, params: wire.ListTasksRequest
    ) -> wire.ListTasksResponse:
        """The caller's tasks with this agent, newest first; artifacts only with
        ``includeArtifacts`` (A2A-13).

        Raises:
            InvalidRequest: ``pageSize`` outside 1 to 100, a negative
                ``historyLength``, or a page token this server didn't issue.
        """
        size = PAGE_SIZE if params.page_size is None else params.page_size
        if not 1 <= size <= MAX_PAGE_SIZE:
            raise InvalidRequest(f"pageSize must be 1 to {MAX_PAGE_SIZE}.")
        history_length = _history(params.history_length)
        state = None if params.status is None else state_of(params.status)
        if params.status is not None and state is None:
            # A state Hotline never writes: no task is in it.
            return wire.ListTasksResponse(
                tasks=[], next_page_token="", page_size=size, total_size=0
            )
        page = await self._hub.list_tasks(
            caller.tenant,
            caller.agent,
            TaskQuery(
                agent=await self._routed(agent, caller),
                # As in A2A's protobuf, an empty string is unset.
                context_id=params.context_id or None,
                state=state,
                updated_after=params.status_timestamp_after,
                page_size=size,
                page_token=params.page_token or "",
            ),
        )
        return wire.ListTasksResponse(
            tasks=[
                task_of(
                    r,
                    history_length=history_length,
                    artifacts=bool(params.include_artifacts),
                )
                for r in page.tasks
            ],
            next_page_token=page.next_page_token,
            page_size=size,
            total_size=page.total,
        )

    async def cancel_task(
        self, agent: str, caller: Caller, params: wire.CancelTaskRequest
    ) -> wire.Task:
        """Cancels the caller's task on this agent's endpoint (A2A-14).

        Raises:
            TaskNotFound: as ``get_task``; nothing is cancelled.
            TaskNotCancelable: it is already terminal.
        """
        routed = await self._routed(agent, caller)
        return task_of(
            await self._hub.cancel(caller.tenant, caller.agent, params.id, agent=routed)
        )

    async def subscribe_to_task(
        self, agent: str, caller: Caller, params: wire.SubscribeToTaskRequest
    ) -> AsyncIterator[wire.StreamResponse | None]:
        """The caller's task on this agent's endpoint as it stands, then its updates,
        as ``send_streaming_message``'s (A2A-11). A failure names the task to poll.

        Raises:
            A2AError: ``-32001``, no such task, or another caller's or agent's;
                ``-32004``, the task is terminal; or a failure, as ``refusals``
                maps it.
        """
        taken: str | None = None
        with refusals(lambda: taken):
            agent = await self._routed(agent, caller)
            record = await self._hub.get(
                caller.tenant, caller.agent, params.id, agent=agent
            )
            if record.state in TERMINAL_STATES:
                text = SETTLED_TASK.format(task_id=record.task_id, state=record.state)
                raise A2AError(UNSUPPORTED_OPERATION, text)
            taken = record.task_id
            async with aclosing(
                frames(self._hub, caller, record.agent, record)
            ) as stream:
                async for frame in stream:
                    yield frame
