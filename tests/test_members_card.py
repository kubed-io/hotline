"""A member's Agent Card declares the Mail extension with its labels and presence
(A2A-19), and a configured agent's card does not."""

from __future__ import annotations

import json

import httpx2
import pytest
from fastmcp import Client

from kubed.hotline.a2a.mapping import MAIL_EXTENSION
from kubed.hotline.domain import DEFAULT_TENANT, Joined, Registration
from kubed.hotline.hub import Members

pytestmark = pytest.mark.unit

CARD = "/agents/ops/x/.well-known/agent-card.json"
NO_AGENT = {"error": "not_found", "detail": "No such agent, or it is disabled."}


@pytest.fixture
async def service(app) -> Members:
    return await app.resolve(Members)


@pytest.fixture
async def joined(service) -> Joined:
    return await service.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x", labels={"role": "code"})
    )


@pytest.fixture
async def client(app) -> httpx2.AsyncClient:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_a_member_card_declares_the_mail_extension(client, joined) -> None:
    response = await client.get(CARD)
    assert response.status_code == 200
    card = response.json()
    assert card["capabilities"]["extensions"] == [
        {
            "uri": MAIL_EXTENSION,
            "required": False,
            "params": {
                "labels": {"role": "code"},
                "presence": "online",
                "waiting": 0,
            },
        }
    ]
    assert card["capabilities"]["streaming"] is False
    assert card["supportedInterfaces"][0]["url"].endswith("/agents/ops/x/a2a")


async def test_presence_is_offline_after_leave(client, service, joined) -> None:
    await service.leave(DEFAULT_TENANT, joined.member_key, joined.member_token)
    response = await client.get(CARD)
    # A2A-5: an offline agent's card is a 404; #21 revisits it knowingly.
    assert (response.status_code, response.json()) == (404, NO_AGENT)


async def test_a_configured_agents_card_has_no_extension(client) -> None:
    card = (await client.get("/agents/assistant/.well-known/agent-card.json")).json()
    assert "extensions" not in card["capabilities"]
    assert card["capabilities"]["streaming"] is True


async def test_a_member_card_declares_waiting_and_not_its_wake(
    app, hub, client, service, joined
) -> None:
    """``params.waiting`` is the box's mail now. A2A-19's ``params.wake`` is not built:
    an offline member's card is a 404 and a presence clears the wake."""
    from kubed.hotline.domain import SendRequest, WakeRecord
    from kubed.hotline.hub import MemberRecords

    params = (await client.get(CARD)).json()["capabilities"]["extensions"][0]["params"]
    assert params == {"labels": {"role": "code"}, "presence": "online", "waiting": 0}
    for text in ("one", "two"):
        await hub.send(
            DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message=text), wait=0
        )
    records = await app.resolve(MemberRecords)
    await records.update_wake(
        DEFAULT_TENANT,
        joined.member_key,
        lambda _: WakeRecord(
            tenant=DEFAULT_TENANT,
            member_key=joined.member_key,
            agent="ops/x",
            state="claimed",
            since="2026-12-09T00:00:00+00:00",
            attempt=1,
            waiting=2,
            by="r",
        ),
    )
    params = (await client.get(CARD)).json()["capabilities"]["extensions"][0]["params"]
    assert params == {"labels": {"role": "code"}, "presence": "online", "waiting": 2}


async def test_the_a2a_sdk_parses_a_member_card(client, joined) -> None:
    pytest.importorskip("a2a")
    from a2a.types import AgentCard
    from google.protobuf.json_format import ParseDict

    body = (await client.get(CARD)).json()
    card = ParseDict(body, AgentCard())
    assert card.name == "x"
    assert [e.uri for e in card.capabilities.extensions] == [MAIL_EXTENSION]
    assert card.capabilities.streaming is False


async def test_card_uri_resource_serves_the_same(app, client, joined) -> None:
    async with Client(app.server) as mcp:
        contents = await mcp.read_resource("a2a://agents/ops/x")
    over_mcp = json.loads(contents[0].text)
    over_http = (await client.get(CARD)).json()
    # The resource has no request, so its interface URL is relative to the hub.
    assert over_mcp["supportedInterfaces"][0]["url"] == "/agents/ops/x/a2a"
    over_http["supportedInterfaces"][0]["url"] = "/agents/ops/x/a2a"
    assert over_mcp == over_http


async def test_a_busy_member_is_present(client, service) -> None:
    await service.register(
        DEFAULT_TENANT, Registration(namespace="ops", name="x", status="busy")
    )
    card = (await client.get(CARD)).json()
    assert card["capabilities"]["extensions"][0]["params"]["presence"] == "online"


async def test_the_card_describes_the_session(client, service) -> None:
    await service.register(
        DEFAULT_TENANT,
        Registration(namespace="ops", name="x", harness="claude", title="Ops X"),
    )
    await service.register(DEFAULT_TENANT, Registration(namespace="ops", name="y"))
    with_harness = (await client.get(CARD)).json()
    bare = (await client.get("/agents/ops/y/.well-known/agent-card.json")).json()
    assert with_harness["name"] == "Ops X"
    assert with_harness["description"] == "A live claude session."
    assert [(s["id"], s["name"], s["description"]) for s in with_harness["skills"]] == [
        ("mail", "Ops X", "A live claude session.")
    ]
    assert bare["name"] == "y"
    assert bare["description"] == "A live session."
    assert bare["skills"][0]["name"] == "y"
