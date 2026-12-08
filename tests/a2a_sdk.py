"""The a2a-sdk client helpers the end-to-end and replica tests share.

Kept out of ``tests.served``, which ``tests/conftest.py`` imports: only the modules
that speak A2A through the SDK load it.
"""

from __future__ import annotations

from typing import Any

import httpx2
from a2a.client import A2ACardResolver, ClientConfig, ClientFactory
from a2a.client import Client as A2AClient
from a2a.types import (
    AgentCard,
    Message,
    Part,
    Role,
    SendMessageRequest,
    StreamResponse,
    Task,
    TaskStatus,
)

from tests.served import BASE


async def a2a_client(
    http: httpx2.AsyncClient, agent: str, tenant: str | None = None, **settings: Any
) -> tuple[AgentCard, A2AClient]:
    """``agent``'s card, as the SDK's resolver reads it, and the SDK's client built
    from it; non-streaming unless ``settings`` say. With ``tenant`` the card is
    fetched in that tenant, so the client sends it by itself."""
    kwargs = {} if tenant is None else {"headers": {"Hotline-Tenant": tenant}}
    card = await A2ACardResolver(http, f"{BASE}/agents/default/{agent}").get_agent_card(
        http_kwargs=kwargs
    )
    settings = {"streaming": False, **settings}
    return card, ClientFactory(ClientConfig(httpx_client=http, **settings)).create(card)


def said(text: str) -> SendMessageRequest:
    message = Message(role=Role.ROLE_USER, message_id="m1", parts=[Part(text=text)])
    return SendMessageRequest(message=message)


async def a2a_send(client: A2AClient, text: str) -> Task:
    """The one task a non-streaming send yields."""
    [event] = [e async for e in client.send_message(said(text))]
    assert event.WhichOneof("payload") == "task", event
    return event.task


def status_of(event: StreamResponse) -> TaskStatus:
    kind = event.WhichOneof("payload")
    return (event.task if kind == "task" else event.status_update).status
