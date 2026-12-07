"""The members' mail over HTTP: inbox take, inbox ack and reply (MBR-3), through the
ASGI app."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable

from kubed.hotline.domain import SendRequest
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
    record = await hub.send("alice", SendRequest(to=to, message=text), wait=0)
    return record.task_id


BODIES = {
    "inbox/take": {},
    "inbox/ack": {"ids": []},
    "reply": {"task_id": "t", "text": "x"},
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


async def test_reply_completes_the_task_with_204(web, hub) -> None:
    got = await join(web)
    task_id = await mail(hub)
    await web.post(url(got, "inbox/take"), json={}, headers=auth(got))
    reply = await web.post(
        url(got, "reply"), json={"task_id": task_id, "text": "done"}, headers=auth(got)
    )
    assert reply.status_code == 204
    assert reply.headers["cache-control"] == NO_STORE
    task = await hub.get("alice", task_id)
    assert task.state.value == "completed"


async def test_another_members_task_is_404_and_a_terminal_one_409(web, hub) -> None:
    mine = await join(web)
    other = await join(web, "other")
    task_id = await mail(hub)
    body = {"task_id": task_id, "text": "done"}
    stranger = await web.post(url(other, "reply"), json=body, headers=auth(other))
    assert stranger.status_code == 404
    assert stranger.json()["error"] == "task_not_found"
    assert task_id not in stranger.text
    missing = await web.post(
        url(mine, "reply"), json={"task_id": "nope", "text": "x"}, headers=auth(mine)
    )
    assert missing.status_code == 404
    assert missing.json()["error"] == "task_not_found"
    first = await web.post(url(mine, "reply"), json=body, headers=auth(mine))
    assert first.status_code == 204
    second = await web.post(url(mine, "reply"), json=body, headers=auth(mine))
    assert second.status_code == 409
    assert second.json()["error"] == "conflict"


@pytest.mark.parametrize(
    "body",
    [
        {"task_id": "t"},
        {"text": "x"},
        {"task_id": 1, "text": "x"},
        {"task_id": "t", "text": " "},
    ],
)
async def test_a_bad_reply_is_a_400(web, body) -> None:
    got = await join(web)
    reply = await web.post(url(got, "reply"), json=body, headers=auth(got))
    assert reply.status_code == 400


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack", "reply"])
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


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack", "reply"])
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


async def test_the_document_lists_the_three_routes(web) -> None:
    paths = (await web.get("/openapi.json")).json()["paths"]
    take = paths["/members/{member_key}/inbox/take"]["post"]
    ack = paths["/members/{member_key}/inbox/ack"]["post"]
    reply = paths["/members/{member_key}/reply"]["post"]
    assert {"200", "204"} <= set(take["responses"])
    assert "200" in ack["responses"]
    assert "204" in reply["responses"]
    for op in (take, ack, reply):
        assert {"400", "403", "404", "503"} <= set(op["responses"])
        assert any(p["name"] == TOKEN for p in op["parameters"])
    assert "409" in reply["responses"]


async def test_a_member_404_stays_not_found(web) -> None:
    got = await join(web)
    gone = await web.post(
        "/members/mbr_nobody/reply", json=BODIES["reply"], headers=auth(got)
    )
    assert gone.status_code == 404
    assert gone.json()["error"] == "not_found"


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


@pytest.mark.parametrize("tail", ["inbox/take", "inbox/ack", "reply"])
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
    # ``mcp.route`` marks every body required: the take's says it may be empty.
    assert "may be empty" in take["description"]
    assert take["summary"].endswith(".")
