"""Claim and redrive a wake (MAIL-17, MAIL-18), over HTTP on both engines:
``POST /members/{member_key}/wake/claim`` and ``POST /members/{member_key}/wake``.

Neither route takes a member token: the key names the box and the caller's gateway is
the authority. Mail goes in through ``Hub.send`` and the wake it sends is read back
through the routes."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from kubed.mcp.bus import Bus

from kubed.hotline.domain import DEFAULT_TENANT, SendRequest
from kubed.hotline.hub import Hub, MemberRecords, Wakes
from kubed.hotline.hub.records import topic
from kubed.hotline.hub.wakes import stuck_key
from tests.fakes import FakeDocket

pytestmark = pytest.mark.unit

TOKEN = "Hotline-Member-Token"
TENANT = "Hotline-Tenant"
NO_STORE = "no-store"
NO_WAKE = {"error": "no_wake", "detail": "this box has no wake."}
STUCK = {"error": "wake_conflict", "detail": "the wake is stuck; redrive it."}
MOVED = {"error": "wake_conflict", "detail": "the wake has moved on."}
PRESENT = {
    "error": "wake_conflict",
    "detail": "the agent is present; nothing to wake.",
}
EMPTY = {"error": "wake_conflict", "detail": "the box is empty; nothing to wake."}
UNKNOWN = "mbr_" + "0" * 32


@pytest.fixture
def app(state):
    return state(
        members={
            "namespaces": [
                {"name": "capped", "wake": {"max_attempts": 1}},
            ]
        }
    )


@pytest.fixture
async def wakes(app, docket: FakeDocket) -> Wakes:
    service = await app.resolve(Wakes)
    docket.provided["wakes"] = service
    return service


@pytest.fixture
async def heard(app, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []
    real = Bus.publish

    async def spy(self: Bus, name: str, message: Any) -> int:
        calls.append((name, message))
        return await real(self, name, message)

    monkeypatch.setattr(Bus, "publish", spy)
    return calls


@pytest.fixture
async def web(app, hub: Hub, wakes: Wakes) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def on(heard: list[tuple[str, Any]], name: str, tenant: str = DEFAULT_TENANT):
    return [m for t, m in heard if t == topic(tenant, name)]


async def absent(
    web, hub: Hub, namespace: str = "ops", name: str = "x", tenant: str = DEFAULT_TENANT
) -> dict[str, str]:
    """A member that joined and left, with one message in its box: a wake is out."""
    headers = {TENANT: tenant}
    reply = await web.post(
        "/members/register",
        json={"namespace": namespace, "name": name},
        headers=headers,
    )
    joined = reply.json()
    left = await web.delete(
        f"/members/{joined['member_key']}",
        headers={TOKEN: joined["member_token"], **headers},
    )
    assert left.status_code == 204
    await hub.send(
        tenant, "alice", SendRequest(to=f"{namespace}/{name}", message="hi"), wait=0
    )
    return joined


def claim(web, key: str, body: Any, **kw: Any):
    return web.post(f"/members/{key}/wake/claim", json=body, **kw)


def redrive(web, key: str, **kw: Any):
    return web.post(f"/members/{key}/wake", **kw)


# --- Claim ---


async def test_a_claim_moves_pending_to_claimed_and_keeps_since(
    web, hub, members: MemberRecords
) -> None:
    key = (await absent(web, hub))["member_key"]
    before = await members.wake(DEFAULT_TENANT, key)
    reply = await claim(web, key, {"by": "runner-1", "ref": "job/7", "note": "up"})
    assert reply.status_code == 200, reply.text
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {
        "member_key": key,
        "state": "claimed",
        "since": before.since,
        "attempt": 1,
        "waiting": 1,
        "by": "runner-1",
        "ref": "job/7",
        "note": "up",
    }
    stored = await members.wake(DEFAULT_TENANT, key)
    assert (stored.state, stored.by) == ("claimed", "runner-1")


async def test_a_second_claim_replaces_by_ref_and_note(web, hub) -> None:
    key = (await absent(web, hub))["member_key"]
    await claim(web, key, {"by": "one", "ref": "r1", "note": "n1"})
    reply = await claim(web, key, {"by": "two"})
    assert reply.status_code == 200
    got = reply.json()
    assert (got["state"], got["by"], got["ref"], got["note"]) == (
        "claimed",
        "two",
        None,
        None,
    )


async def test_a_failed_claim_moves_the_box_to_stuck_and_publishes_wake_stuck(
    web, hub, heard
) -> None:
    key = (await absent(web, hub))["member_key"]
    reply = await claim(web, key, {"by": "r", "failed": True, "note": "no node"})
    assert reply.status_code == 200
    assert (reply.json()["state"], reply.json()["note"]) == ("stuck", "no node")
    [event] = on(heard, "wake.stuck")
    assert event["member_key"] == key
    assert event["agent"] == "ops/x"
    assert event["wake"] == reply.json()
    again = await claim(web, key, {"by": "r"})
    assert again.status_code == 409
    assert len(on(heard, "wake.stuck")) == 1


async def test_a_failed_claim_without_a_note_is_400(web, hub, heard) -> None:
    key = (await absent(web, hub))["member_key"]
    reply = await claim(web, key, {"by": "r", "failed": True})
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"
    assert on(heard, "wake.stuck") == []
    after = await claim(web, key, {"by": "r"})
    assert after.json()["state"] == "claimed"


@pytest.mark.parametrize(
    "body",
    [{}, {"by": ""}, {"by": "r", "attempt": 0}, {"by": "r", "attempt": "1"}],
)
async def test_a_bad_claim_body_is_400(web, hub, body) -> None:
    key = (await absent(web, hub))["member_key"]
    reply = await claim(web, key, body)
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"


async def test_a_claim_naming_another_attempt_is_409(web, hub) -> None:
    key = (await absent(web, hub))["member_key"]
    reply = await claim(web, key, {"by": "r", "attempt": 2})
    assert reply.status_code == 409
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == MOVED
    ok = await claim(web, key, {"by": "r", "attempt": 1})
    assert ok.status_code == 200


async def test_a_claim_on_a_stuck_box_is_409(web, hub, docket) -> None:
    key = (await absent(web, hub))["member_key"]
    await docket.fire(stuck_key(DEFAULT_TENANT, key, 1))
    reply = await claim(web, key, {"by": "r"})
    assert reply.status_code == 409
    assert reply.json() == STUCK


async def test_a_claim_on_a_box_without_a_wake_is_404_no_wake(web, hub) -> None:
    joined = (
        await web.post("/members/register", json={"namespace": "ops", "name": "y"})
    ).json()
    for key in (joined["member_key"], UNKNOWN):
        reply = await claim(web, key, {"by": "r"})
        assert reply.status_code == 404
        assert reply.headers["cache-control"] == NO_STORE
        assert reply.json() == NO_WAKE


async def test_a_malformed_key_is_404_without_asking_the_store(web, asked) -> None:
    for key in ("nope", "mbr_xyz", "mbr_" + "0" * 31):
        asked.clear()
        reply = await claim(web, key, {"by": "r"})
        assert reply.status_code == 404
        assert reply.json() == NO_WAKE
        assert asked == []
        reply = await redrive(web, key)
        assert reply.status_code == 404
        assert reply.json() == NO_WAKE
        assert asked == []


# --- Redrive ---


async def test_a_redrive_sends_attempt_n_plus_one_past_the_cap(
    web, hub, docket, heard, members: MemberRecords
) -> None:
    key = (await absent(web, hub, namespace="capped"))["member_key"]
    await docket.fire(stuck_key(DEFAULT_TENANT, key, 1))
    assert (await members.wake(DEFAULT_TENANT, key)).state == "stuck"
    before = len(on(heard, "wake"))
    reply = await redrive(web, key)
    assert reply.status_code == 200, reply.text
    assert reply.headers["cache-control"] == NO_STORE
    got = reply.json()
    assert (got["state"], got["attempt"], got["waiting"]) == ("pending", 2, 1)
    assert (got["by"], got["ref"], got["note"]) == (None, None, None)
    events = on(heard, "wake")
    assert len(events) == before + 1
    assert events[-1]["attempt"] == 2
    assert events[-1]["member_key"] == key
    assert stuck_key(DEFAULT_TENANT, key, 2) in docket.whens


async def test_a_redrive_of_a_claimed_box_sends_again(web, hub, heard) -> None:
    key = (await absent(web, hub))["member_key"]
    await claim(web, key, {"by": "r"})
    reply = await redrive(web, key)
    assert reply.status_code == 200
    assert (reply.json()["state"], reply.json()["attempt"]) == ("pending", 2)
    assert reply.json()["by"] is None
    assert [e["attempt"] for e in on(heard, "wake")] == [1, 2]


async def test_a_redrive_with_no_record_sends_attempt_one(
    web, hub, heard, members: MemberRecords
) -> None:
    """Mail in the box of an absent member whose wake record is gone."""
    key = (await absent(web, hub))["member_key"]
    await members.clear_wake(DEFAULT_TENANT, key)
    reply = await redrive(web, key)
    assert reply.status_code == 200, reply.text
    assert (reply.json()["state"], reply.json()["attempt"]) == ("pending", 1)
    assert on(heard, "wake")[-1]["attempt"] == 1
    assert (await members.wake(DEFAULT_TENANT, key)).state == "pending"


async def test_a_redrive_of_a_present_member_or_an_empty_box_is_409(web) -> None:
    joined = (
        await web.post("/members/register", json={"namespace": "ops", "name": "p"})
    ).json()
    key = joined["member_key"]
    reply = await redrive(web, key)
    assert reply.status_code == 409
    assert reply.json() == PRESENT
    await web.delete(f"/members/{key}", headers={TOKEN: joined["member_token"]})
    empty = await redrive(web, key)
    assert empty.status_code == 409
    assert empty.json() == EMPTY


async def test_a_redrive_of_a_box_nobody_knows_is_404(web) -> None:
    reply = await redrive(web, UNKNOWN)
    assert reply.status_code == 404
    assert reply.json() == NO_WAKE


# --- Tokens and tenants ---


async def test_claim_and_redrive_ignore_a_member_token(web, hub) -> None:
    joined = await absent(web, hub)
    key = joined["member_key"]
    wrong = {TOKEN: "not-the-token"}
    right = {TOKEN: joined["member_token"]}
    for headers in ({}, wrong, right):
        reply = await claim(web, key, {"by": "r"}, headers=headers)
        assert reply.status_code == 200, headers
        assert reply.json()["state"] == "claimed"
    for headers in ({}, wrong, right):
        reply = await redrive(web, key, headers=headers)
        assert reply.status_code == 200, headers
        assert reply.json()["state"] == "pending"
    for headers in ({}, wrong):
        miss = await claim(web, UNKNOWN, {"by": "r"}, headers=headers)
        assert (miss.status_code, miss.json()) == (404, NO_WAKE)


async def test_wake_routes_in_another_tenant_are_404(web, hub, members) -> None:
    key = (await absent(web, hub))["member_key"]
    other = {TENANT: "work"}
    reply = await claim(web, key, {"by": "r"}, headers=other)
    assert (reply.status_code, reply.json()) == (404, NO_WAKE)
    reply = await redrive(web, key, headers=other)
    assert (reply.status_code, reply.json()) == (404, NO_WAKE)
    mine = await claim(web, key, {"by": "r"})
    assert mine.status_code == 200
    work = (await absent(web, hub, tenant="work", name="w"))["member_key"]
    own = await claim(web, work, {"by": "r"}, headers=other)
    assert own.status_code == 200
    away = await claim(web, work, {"by": "r"})
    assert (away.status_code, away.json()) == (404, NO_WAKE)
