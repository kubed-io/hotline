"""The members' mail over HTTP: inbox take and inbox ack (MBR-3), through the
ASGI app."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, SendRequest
from kubed.hotline.hub import Hub

pytestmark = pytest.mark.unit

TOKEN = "Hotline-Member-Token"
BUSY = "Hotline's store is busy; try again."
NO_STORE = "no-store"


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    """``hub`` is taken so Docket is the fake one: no test serves."""
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def join(web, name: str = "code-245") -> dict[str, str]:
    reply = await web.post("/members/register", json={"namespace": "ops", "name": name})
    assert reply.status_code == 200, reply.text
    return reply.json()


def auth(joined: dict[str, str]) -> dict[str, str]:
    return {TOKEN: joined["member_token"]}


async def mail(hub: Hub, to: str = "ops/code-245", text: str = "hello") -> str:
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to=to, message=text), wait=0
    )
    return record.task_id


BODIES = {
    "inbox/take": {},
    "inbox/ack": {"ids": []},
}


def url(joined: dict[str, str], tail: str) -> str:
    return f"/members/{joined['member_key']}/{tail}"


async def test_take_answers_messages_and_no_store(web, hub) -> None:
    got = await join(web)
    task_id = await mail(hub)
    reply = await web.post(url(got, "inbox/take"), json={}, headers=auth(got))
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == NO_STORE
    [one] = reply.json()["messages"]
    assert one["task_id"] == task_id
    assert one["text"] == "hello"
    assert one["from"] and one["context_id"] and one["id"]
    assert set(one) == {"id", "from", "task_id", "context_id", "text"}


async def test_take_with_no_body_or_no_mail_is_204(web) -> None:
    got = await join(web)
    reply = await web.post(url(got, "inbox/take"), headers=auth(got))
    assert reply.status_code == 204
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.content == b""


async def test_take_honours_count(web, hub) -> None:
    got = await join(web)
    for text in ("a", "b", "c"):
        await mail(hub, text=text)
    reply = await web.post(url(got, "inbox/take"), json={"count": 2}, headers=auth(got))
    assert len(reply.json()["messages"]) == 2


@pytest.mark.parametrize(
    "body",
    [
        {"count": 0},
        {"count": -1},
        {"count": True},
        {"count": "2"},
        {"count": 1.5},
        {"wait": -1},
        {"wait": "soon"},
        {"wait": True},
        {"extra": 1},
        [],
    ],
)
async def test_a_bad_take_is_a_400(web, body) -> None:
    got = await join(web)
    reply = await web.post(url(got, "inbox/take"), json=body, headers=auth(got))
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"
    assert reply.headers["cache-control"] == NO_STORE


async def test_ack_answers_how_many(web, hub) -> None:
    got = await join(web)
    await mail(hub)
    taken = await web.post(url(got, "inbox/take"), json={}, headers=auth(got))
    ids = [m["id"] for m in taken.json()["messages"]]
    reply = await web.post(url(got, "inbox/ack"), json={"ids": ids}, headers=auth(got))
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {"acked": 1}
    again = await web.post(url(got, "inbox/ack"), json={"ids": ids}, headers=auth(got))
    assert again.json() == {"acked": 0}


@pytest.mark.parametrize(
    "body", [{"ids": ["not-an-id"]}, {"ids": [1]}, {"ids": "x"}, {}, {"ids": []}]
)
async def test_a_malformed_ack_is_a_400_or_nothing(web, body) -> None:
    got = await join(web)
    reply = await web.post(url(got, "inbox/ack"), json=body, headers=auth(got))
    if body == {"ids": []}:
        assert reply.json() == {"acked": 0}
        return
    assert reply.status_code == 400
    assert "not-an-id" not in reply.text


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack"])
async def test_a_missing_or_wrong_token_is_403_and_a_bad_key_404(web, tail) -> None:
    got = await join(web)
    body = BODIES[tail]
    for headers in ({}, {TOKEN: "mtk_wrong"}):
        reply = await web.post(url(got, tail), json=body, headers=headers)
        assert reply.status_code == 403
        assert "mtk_wrong" not in reply.text
    gone = await web.post("/members/mbr_nobody/" + tail, json=body, headers=auth(got))
    assert gone.status_code == 404
    odd = await web.post("/members/..%2Fx/" + tail, json=body, headers=auth(got))
    assert odd.status_code == 404


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack"])
async def test_a_store_failure_is_a_503_with_a_fixed_text(
    web, monkeypatch: pytest.MonkeyPatch, tail
) -> None:
    got = await join(web)

    async def boom(self, *a: Any, **k: Any):
        raise StoreUnavailable("redis at 10.0.0.1 down")

    monkeypatch.setattr(Store, "get", boom)
    monkeypatch.setattr(Store, "update", boom)
    reply = await web.post(
        url(got, tail),
        json=BODIES[tail],
        headers=auth(got),
    )
    assert reply.status_code == 503
    assert reply.json() == {"error": "unavailable", "detail": BUSY}
    assert "10.0.0.1" not in reply.text
    assert reply.headers["cache-control"] == NO_STORE


async def test_a_store_conflict_is_a_503_too(web, monkeypatch) -> None:
    got = await join(web)

    async def boom(self, *a: Any, **k: Any):
        raise StoreConflict("key hotline:secret")

    monkeypatch.setattr(Store, "get", boom)
    monkeypatch.setattr(Store, "update", boom)
    reply = await web.post(url(got, "inbox/take"), json={}, headers=auth(got))
    assert reply.status_code == 503
    assert "secret" not in reply.text


async def test_the_document_lists_the_two_routes(web) -> None:
    paths = (await web.get("/openapi.json")).json()["paths"]
    take = paths["/members/{member_key}/inbox/take"]["post"]
    ack = paths["/members/{member_key}/inbox/ack"]["post"]
    assert {"200", "204"} <= set(take["responses"])
    assert "200" in ack["responses"]
    for op in (take, ack):
        assert {"400", "403", "404", "503"} <= set(op["responses"])
        assert any(p["name"] == TOKEN for p in op["parameters"])


@pytest.mark.parametrize(
    "raw",
    [
        '{"wait": 1' + "0" * 400 + "}",
        '{"count": 1' + "0" * 30 + "}",
        '{"count": 1001}',
    ],
)
async def test_a_huge_number_in_a_take_is_a_400(web, raw: str) -> None:
    got = await join(web)
    reply = await web.post(
        url(got, "inbox/take"),
        content=raw,
        headers={**auth(got), "content-type": "application/json"},
    )
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"
    assert reply.headers["cache-control"] == NO_STORE


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack"])
async def test_a_member_that_has_left_is_403(web, tail) -> None:
    got = await join(web)
    left = await web.delete(f"/members/{got['member_key']}", headers=auth(got))
    assert left.status_code == 204
    reply = await web.post(url(got, tail), json=BODIES[tail], headers=auth(got))
    assert reply.status_code == 403
    assert reply.json()["error"] == "forbidden"
    assert reply.headers["cache-control"] == NO_STORE


async def test_the_take_summary_is_a_whole_sentence(web) -> None:
    take = (await web.get("/openapi.json")).json()["paths"][
        "/members/{member_key}/inbox/take"
    ]["post"]
    # The body may be empty, and the document says so (``body_required=False``).
    assert take["requestBody"]["required"] is False
    assert take["summary"].endswith(".")
