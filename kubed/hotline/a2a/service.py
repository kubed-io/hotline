"""The A2A methods, over the hub: wire in, wire out (A2A-5 to A2A-15).

``METHODS`` is the whole served surface: a method's name, the model its ``params``
validate as, and the ``A2A`` method that answers it. A name in ``UNSUPPORTED`` is
answered ``-32004``; any other is ``-32601``. There are no 0.3 aliases (A2A-4).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import NamedTuple

from pydantic import BaseModel

from ..caller import Caller
from ..config import A2ASettings, canonical
from ..domain import EVERY, InvalidRequest, Selection, TaskQuery
from ..hub import Hub
from ..names import package_version
from . import wire
from .mapping import card_of, state_of, task_of

_ISSUE = "kubed-io/hotline#7"

# ListTasks' pageSize: its default, and the most it may be (A2A-13).
PAGE_SIZE = 50
MAX_PAGE_SIZE = 100


def _history(history_length: int | None) -> int | None:
    """``historyLength``, refused before the hub is called when negative."""
    if history_length is not None and history_length < 0:
        raise InvalidRequest("historyLength must be 0 or more.")
    return history_length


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

UNSUPPORTED = frozenset(
    {
        "CreateTaskPushNotificationConfig",
        "GetTaskPushNotificationConfig",
        "ListTaskPushNotificationConfigs",
        "DeleteTaskPushNotificationConfig",
        "GetExtendedAgentCard",
    }
)


class A2A:
    """Every method takes the agent the URL named and the request's caller."""

    def __init__(self, hub: Hub, settings: A2ASettings) -> None:
        self._hub = hub
        self.settings = settings

    async def card(
        self, agent: str, *, base_url: str, scope: Selection = EVERY
    ) -> wire.AgentCard:
        """The card of the agent at the address ``agent``, its interface under
        ``base_url`` (A2A-5).

        Raises:
            UnknownAgent: no such agent, or none in ``scope``.
            AgentOffline: the agent is disabled.
        """
        card = await self._hub.directory.require(agent, scope=scope)
        return card_of(card, base_url=base_url, version=package_version())

    async def default_agent(self) -> str | None:
        """The canonical address of ``a2a.default_agent``, or of the sole configured
        agent whatever its status, or None (A2A-6)."""
        if self.settings.default_agent is not None:
            return canonical(self.settings.default_agent)
        cards = await self._hub.directory.cards(status="all")
        if len(cards) != 1:
            return None
        return canonical(f"{cards[0].namespace}/{cards[0].name}")

    async def send_message(
        self, agent: str, caller: Caller, params: wire.SendMessageRequest
    ) -> wire.SendMessageResponse:
        """Blocking until terminal or input-required, unless
        ``configuration.returnImmediately`` (A2A-9)."""
        raise NotImplementedError(f"A2A-9: {_ISSUE}")

    def send_streaming_message(
        self, agent: str, caller: Caller, params: wire.SendMessageRequest
    ) -> AsyncIterator[wire.StreamResponse]:
        """The task, then its updates, closing after a terminal or interrupted
        state (A2A-10)."""
        raise NotImplementedError(f"A2A-10: {_ISSUE}")

    async def get_task(
        self, agent: str, caller: Caller, params: wire.GetTaskRequest
    ) -> wire.Task:
        """The caller's task on this agent's endpoint (A2A-12).

        Raises:
            InvalidRequest: ``historyLength`` is negative.
            TaskNotFound: no such task, or it is another caller's or agent's.
        """
        history_length = _history(params.history_length)
        record = await self._hub.get(caller.agent, params.id, agent=agent)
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
            caller.agent,
            TaskQuery(
                agent=canonical(agent),
                context_id=params.context_id,
                state=state,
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
        return task_of(await self._hub.cancel(caller.agent, params.id, agent=agent))

    def subscribe_to_task(
        self, agent: str, caller: Caller, params: wire.SubscribeToTaskRequest
    ) -> AsyncIterator[wire.StreamResponse]:
        raise NotImplementedError(f"A2A-11: {_ISSUE}")
