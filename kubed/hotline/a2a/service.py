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
from ..config import A2ASettings
from ..hub import Hub
from . import wire

_ISSUE = "kubed-io/hotline#7"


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

    async def card(self, name: str, *, base_url: str) -> wire.AgentCard:
        """The agent's card (A2A-5).

        Raises:
            UnknownAgent: no such agent, or it is disabled.
        """
        raise NotImplementedError(f"A2A-5: {_ISSUE}")

    async def default_agent(self) -> str | None:
        """``a2a.default_agent``, or the sole agent, or None (A2A-6)."""
        raise NotImplementedError(f"A2A-6: {_ISSUE}")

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
        raise NotImplementedError(f"A2A-12: {_ISSUE}")

    async def list_tasks(
        self, agent: str, caller: Caller, params: wire.ListTasksRequest
    ) -> wire.ListTasksResponse:
        raise NotImplementedError(f"A2A-13: {_ISSUE}")

    async def cancel_task(
        self, agent: str, caller: Caller, params: wire.CancelTaskRequest
    ) -> wire.Task:
        raise NotImplementedError(f"A2A-14: {_ISSUE}")

    def subscribe_to_task(
        self, agent: str, caller: Caller, params: wire.SubscribeToTaskRequest
    ) -> AsyncIterator[wire.StreamResponse]:
        raise NotImplementedError(f"A2A-11: {_ISSUE}")
