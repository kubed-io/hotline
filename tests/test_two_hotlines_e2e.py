"""One Hotline reaching an agent through another (BCK-26, A2A-9): two real
compositions, each with its lifespan and Docket worker. The caller speaks MCP to the
near one, whose ``a2a`` backend speaks to the far one, whose n8n agent
(``N8nMock``) asks two approvals for "send an email".

Nothing inside either Hotline is faked: the only override is each backend's HTTP
client, the near one's reaching the far app itself.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from fastmcp import Client

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.main import create_app
from tests.mock_backends import N8nMock
from tests.served import (  # noqa: F401 - fast_checks is a fixture
    ENDS,
    config,
    fast_checks,
    n8n_config,
    serving,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("fast_checks")]

FAR = "https://far.example.com"
CARD = f"{FAR}/agents/{{namespace}}/{{name}}/.well-known/agent-card.json"
NEAR_TOKEN = "near-token"
FAR_TOKEN = "far-token"


@dataclass
class FarApp:
    """The far Hotline as the near one's mock: its own ASGI app, which records the
    ``Authorization`` of each request it takes."""

    asgi: Any
    signed: set[str | None]

    async def app(self, scope: Any, receive: Any, send: Any) -> None:
        given = dict(scope["headers"]).get(b"authorization")
        self.signed.add(None if given is None else given.decode())
        await self.asgi(scope, receive, send)

    def release(self) -> None:
        """Nothing to let go: it holds nothing. ``serving`` calls it."""


@dataclass
class Chain:
    """A caller of the near Hotline, and what the far side saw."""

    client: Client
    n8n: N8nMock
    far: FarApp

    async def send(self, **arguments: Any) -> dict[str, Any]:
        async with asyncio.timeout(ENDS):
            result = await self.client.call_tool(
                "send_message", {"to": "assistant", "wait_seconds": ENDS, **arguments}
            )
        return result.structured_content

    async def asked(self) -> dict[str, Any]:
        """The view of a task the far agent's two approvals pause."""
        return await self.send(message="send an email")

    def saw(self) -> list[tuple[str, Any]]:
        """Each answer the far agent was given: its call, and the body."""
        return [
            (r.path.rsplit("/", 1)[1], r.json)
            for r in self.n8n.requests
            if "/approvals/" in r.path
        ]


@pytest.fixture
def chained(engine, own_prefix):
    @asynccontextmanager
    async def chain(
        *, signed_in: bool = False, tenant: str = DEFAULT_TENANT
    ) -> AsyncIterator[Chain]:
        far_store = {**engine, "store": {**engine["store"], "prefix": own_prefix}}
        far = {**n8n_config(far_store), "a2a": {"public_url": FAR}}
        card = CARD if tenant == DEFAULT_TENANT else f"{CARD}?tenant={tenant}"
        hub: dict[str, Any] = {"name": "far", "kind": "a2a", "card_url": card}
        near = {
            **config(engine),
            "backends": [hub],
            "agents": [
                {"name": "assistant", "backend": "far", "description": "Far away."}
            ],
        }
        headers: dict[str, str | None] = {}
        if signed_in:
            far["auth"] = {"token": FAR_TOKEN}
            near["auth"] = {"token": NEAR_TOKEN}
            hub["auth"] = {"type": "bearer", "token": FAR_TOKEN}
            headers["Authorization"] = f"Bearer {NEAR_TOKEN}"
        if tenant != DEFAULT_TENANT:
            headers["Hotline-Tenant"] = tenant
        n8n = N8nMock()
        async with serving(create_app(far), n8n) as far_served:
            app = FarApp(far_served.asgi, set())
            async with (
                serving(create_app(near), app) as served,
                served.mcp(headers, mode="legacy") as client,
            ):
                yield Chain(client, n8n, app)

    return chain


async def test_the_far_agents_approvals_are_shown_as_a_local_agents(chained) -> None:
    async with chained() as chain:
        # n8n's arguments may be text already, which the far Hotline shows as it is.
        chain.n8n.arguments = '{"to": "ana\u202e@example.com\u2028"}'
        view = await chain.asked()
    assert view["state"] == "input_required"
    assert [
        (p["input_id"], p["kind"], p["prompt"], p["options"], p["value_schema"]["type"])
        for p in view["pending_inputs"]
    ] == [
        (
            call,
            "approval",
            "assistant asks to run `Send email` with "
            '{"to": "ana\\u202e@example.com\\u2028"}',
            [],
            "boolean",
        )
        for call in ("call-1", "call-2")
    ]
    assert "inputs={'call-1': true|false" in view["status_message"]
    # The far Hotline's own words say how to answer it, not how to answer this one.
    assert "data part" not in str(view)


async def test_one_approved_and_one_refused_reach_the_far_agent_so(chained) -> None:
    async with chained() as chain:
        view = await chain.asked()
        done = await chain.send(
            task_id=view["task_id"],
            inputs={"call-1": True, "call-2": False},
            message="not that one",
        )
        saw = chain.saw()
    assert saw == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": False, "reason": "not that one"}),
    ]
    assert done["state"] == "completed"
    assert done["message"] == "call-2 rejected: not that one"


@pytest.mark.parametrize(
    ("signed_in", "tenant"),
    [(False, DEFAULT_TENANT), (True, "acme")],
    ids=["open", "signed-in-tenant"],
)
async def test_a_refusal_of_both_refuses_both(
    chained, signed_in: bool, tenant: str
) -> None:
    async with chained(signed_in=signed_in, tenant=tenant) as chain:
        view = await chain.asked()
        done = await chain.send(
            task_id=view["task_id"],
            inputs={"call-1": False, "call-2": False},
            message="no",
        )
        saw, signed = chain.saw(), chain.far.signed
    refused = {"approved": False, "reason": "no"}
    assert saw == [("call-1", refused), ("call-2", refused)]
    assert done["state"] == "completed"
    assert signed == {f"Bearer {FAR_TOKEN}" if signed_in else None}


async def test_an_input_left_out_stays_pending(chained) -> None:
    async with chained() as chain:
        view = await chain.asked()
        half = await chain.send(task_id=view["task_id"], inputs={"call-1": True})
        first = chain.saw()
        done = await chain.send(task_id=view["task_id"], inputs={"call-2": False})
        saw = chain.saw()
    assert half["state"] == "input_required"
    assert [p["input_id"] for p in half["pending_inputs"]] == ["call-2"]
    assert first == [("call-1", {"approved": True})]
    assert [(call, body["approved"]) for call, body in saw] == [
        ("call-1", True),
        ("call-2", False),
    ]
    assert done["state"] == "completed"
