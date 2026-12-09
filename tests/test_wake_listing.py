"""The wake in ``GET /agents`` and the ``a2a://agents`` rows (MAIL-8, HTTP-2, MCP-7),
and the card's ``waiting`` (A2A-19), over HTTP and MCP on both engines. Mail goes in
through ``Hub.send``; the stuck timer is the fake Docket's."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from fastmcp import Client

from kubed.hotline.domain import DEFAULT_TENANT, Registration, SendRequest
from kubed.hotline.hub import Hub, Members, Wakes
from tests.fakes import FakeDocket, fire_stuck
from tests.test_library import ext_request

pytestmark = pytest.mark.unit

TENANT = "Hotline-Tenant"
BAD = {
    "error": "invalid_request",
    "detail": "wake must be pending, claimed or stuck.",
}


@pytest.fixture
def app(state):
    return state(members={"namespaces": [{"name": "open", "mailbox": "open"}]})


@pytest.fixture
async def wakes(app, docket: FakeDocket) -> Wakes:
    service = await app.resolve(Wakes)
    docket.provided["wakes"] = service
    return service


@pytest.fixture
async def web(app, hub: Hub, wakes: Wakes) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def mail(hub: Hub, to: str, tenant: str = DEFAULT_TENANT) -> None:
    await hub.send(tenant, "alice", SendRequest(to=to, message="hi"), wait=0)


async def absent(
    app, hub: Hub, name: str, namespace: str = "ops", tenant: str = DEFAULT_TENANT
) -> str:
    """A member that joined and left, with mail in its box: a wake is out."""
    members = await app.resolve(Members)
    joined = await members.register(
        tenant, Registration(namespace=namespace, name=name)
    )
    await members.leave(tenant, joined.member_key, joined.member_token)
    await mail(hub, f"{namespace}/{name}", tenant)
    return joined.member_key


def by_name(body: dict[str, Any]) -> dict[str, Any]:
    return {a["name"]: a for a in body["agents"]}


async def test_agents_entries_carry_their_wake(app, web, hub) -> None:
    key = await absent(app, hub, "sleeper")
    members = await app.resolve(Members)
    await members.register(DEFAULT_TENANT, Registration(namespace="ops", name="up"))
    web_agents = by_name((await web.get("/agents")).json())
    wake = web_agents["sleeper"]["wake"]
    assert wake["member_key"] == key
    assert (wake["state"], wake["attempt"], wake["waiting"]) == ("pending", 1, 1)
    assert web_agents["up"]["wake"] is None
    assert web_agents["assistant"]["wake"] is None


async def test_a2a_agents_rows_carry_a_members_wake(app, web, hub) -> None:
    """A member's row says its wake in its description and carries it in ``_meta``,
    as ``GET /agents`` shows it, through a directory read and ``_index.json``."""
    await absent(app, hub, "sleeper")
    members = await app.resolve(Members)
    await members.register(DEFAULT_TENANT, Registration(namespace="ops", name="up"))
    shown = by_name((await web.get("/agents")).json())
    async with Client(app.server) as client:
        read = await ext_request(client, "resources/directory/read", uri="a2a://agents")
        index = json.loads(
            (await client.read_resource("a2a://agents/_index.json"))[0].text
        )
    for rows in (read["resources"], index):
        by_uri = {row["uri"]: row for row in rows}
        sleeper = by_uri["a2a://agents/ops/sleeper"]
        assert sleeper["description"].startswith("sleeper (offline, wake pending). ")
        assert sleeper["_meta"]["io.kubed.hotline/wake"] == shown["sleeper"]["wake"]
        up = by_uri["a2a://agents/ops/up"]
        assert up["description"].startswith("up (online). ")
        assert up["_meta"]["io.kubed.hotline/wake"] is None
        assert (
            by_uri["a2a://agents/default/assistant"]["_meta"]["io.kubed.hotline/wake"]
            is None
        )


async def test_the_plain_listing_holds_no_open_box(app, web, hub) -> None:
    await mail(hub, "open/ghost")
    agents = by_name((await web.get("/agents")).json())
    assert "ghost" not in agents


async def test_a_stuck_open_box_is_listed_and_redriven(
    app, web, hub, docket: FakeDocket
) -> None:
    await mail(hub, "open/ghost")
    wake = by_name((await web.get("/agents?wake=pending")).json())["ghost"]["wake"]
    key = wake["member_key"]
    await fire_stuck(app, docket, key)
    listed = (await web.get("/agents?wake=stuck")).json()
    [card] = [a for a in listed["agents"] if a["name"] == "ghost"]
    assert (card["namespace"], card["kind"], card["status"]) == (
        "open",
        "member",
        "offline",
    )
    assert card["wake"]["state"] == "stuck"
    assert card["wake"]["member_key"] == key
    redriven = await web.post(f"/members/{card['wake']['member_key']}/wake")
    assert redriven.status_code == 200
    assert (redriven.json()["state"], redriven.json()["attempt"]) == ("pending", 2)
    assert by_name((await web.get("/agents?wake=stuck")).json()).get("ghost") is None


async def test_agents_filtered_by_wake_lists_only_that_state(
    app, web, hub, docket: FakeDocket
) -> None:
    pending = await absent(app, hub, "p")
    claimed = await absent(app, hub, "c")
    stuck = await absent(app, hub, "s")
    await mail(hub, "open/o")
    await web.post(f"/members/{claimed}/wake/claim", json={"by": "r"})
    await fire_stuck(app, docket, stuck)
    for state, expected in (
        ("pending", {"p", "o"}),
        ("claimed", {"c"}),
        ("stuck", {"s"}),
    ):
        got = (await web.get(f"/agents?wake={state}")).json()
        assert {a["name"] for a in got["agents"]} == expected, state
        assert {a["wake"]["state"] for a in got["agents"]} == {state}
    assert pending
    both = await web.get("/agents?wake=stuck&namespace=ops&status=offline")
    assert [a["name"] for a in both.json()["agents"]] == ["s"]


async def test_wake_filter_is_per_tenant(app, web, hub) -> None:
    await absent(app, hub, "mine")
    await absent(app, hub, "theirs", tenant="work")
    await mail(hub, "open/ghost", "work")
    ours = (await web.get("/agents?wake=pending")).json()
    assert {a["name"] for a in ours["agents"]} == {"mine"}
    work = (await web.get("/agents?wake=pending", headers={TENANT: "work"})).json()
    assert {a["name"] for a in work["agents"]} == {"theirs", "ghost"}
    plain = (await web.get("/agents", headers={TENANT: "work"})).json()
    assert "mine" not in {a["name"] for a in plain["agents"]}


@pytest.mark.parametrize("value", ["", "done", "PENDING", "all"])
async def test_a_bad_wake_filter_is_400(web, value) -> None:
    reply = await web.get("/agents", params={"wake": value})
    assert (reply.status_code, reply.json()) == (400, BAD)


async def test_a_wake_filter_under_a_selection_keeps_the_selected(
    app, web, hub
) -> None:
    await absent(app, hub, "p")
    await absent(app, hub, "q")
    got = await web.get("/agents?wake=pending&agents=ops/p")
    assert [a["name"] for a in got.json()["agents"]] == ["p"]
    shown = await web.get("/agents?agents=ops/p")
    assert shown.json()["agents"][0]["wake"]["state"] == "pending"
