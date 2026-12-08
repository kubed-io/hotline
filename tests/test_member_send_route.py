"""``POST /members/{member_key}/send`` (#15, Decided 7), through the ASGI app, on both
engines: a member's send has its address as the caller, and answers the mail it holds
from the one it sends to."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import Hub

pytestmark = pytest.mark.unit

TOKEN = "Hotline-Member-Token"
NO_STORE = "no-store"
SECRET = "secret"


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    """``hub`` is taken so Docket is the fake one: no test serves."""
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def join(web, name: str) -> dict[str, str]:
    reply = await web.post("/members/register", json={"namespace": "ops", "name": name})
    assert reply.status_code == 200, reply.text
    return reply.json()


def auth(joined: dict[str, str]) -> dict[str, str]:
    return {TOKEN: joined["member_token"]}


async def send(web, joined: dict[str, str], body: Any, **kw: Any) -> httpx2.Response:
    return await web.post(
        f"/members/{joined['member_key']}/send",
        json=body,
        headers=kw.pop("headers", auth(joined)),
        **kw,
    )


async def test_a_send_opens_a_task_to_a_member(web) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    reply = await send(web, a, {"to": "ops/b", "text": "hi"})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == NO_STORE
    got = reply.json()
    assert set(got) == {"task_id", "state"}
    assert got["state"] == "submitted"


async def test_a_send_answers_the_open_task(web, hub: Hub) -> None:
    a, b = await join(web, "a"), await join(web, "b")
    opened = (await send(web, a, {"to": "ops/b", "text": "question"})).json()
    taken = await web.post(
        f"/members/{b['member_key']}/inbox/take", json={}, headers=auth(b)
    )
    assert taken.json()["messages"][0]["text"] == "question"
    reply = await send(web, b, {"to": "ops/a", "text": "answer"})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {"task_id": opened["task_id"], "state": "completed"}
    record = await hub.get(DEFAULT_TENANT, "ops/a", opened["task_id"])
    assert record.state == TaskState.COMPLETED
    assert record.caller == "ops/a"


async def test_an_unknown_target_is_a_404_that_quotes_nothing(web) -> None:
    a = await join(web, "a")
    reply = await send(web, a, {"to": "ops/nobody" + SECRET, "text": "hi"})
    assert reply.status_code == 404
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {"error": "unknown_agent", "detail": "no such agent"}
    assert SECRET not in reply.text


async def test_an_unknown_context_is_refused_with_a_fixed_text(web) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    reply = await send(
        web, a, {"to": "ops/b", "text": "hi", "context_id": "ctx_" + SECRET}
    )
    assert reply.status_code == 404
    assert reply.json()["error"] == "context_not_found"
    assert SECRET not in reply.text


async def test_a_disabled_agent_is_a_409_agent_offline(web) -> None:
    a = await join(web, "a")
    reply = await send(web, a, {"to": "reviewer", "text": "hi"})
    assert reply.status_code == 409
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {"error": "agent_offline", "detail": "the agent is offline"}


async def test_a_busy_conversation_is_a_409_context_busy(web, hub: Hub) -> None:
    """The fake Docket runs no turn, so the configured agent's task stays submitted
    and the conversation it holds is busy for the next send."""
    a = await join(web, "a")
    first = await send(web, a, {"to": "assistant", "text": "one"})
    assert first.status_code == 200, first.text
    held = await hub.get(DEFAULT_TENANT, "ops/a", first.json()["task_id"])
    reply = await send(
        web, a, {"to": "assistant", "text": "two", "context_id": held.context_id}
    )
    assert reply.status_code == 409
    assert reply.headers["cache-control"] == NO_STORE
    assert reply.json() == {
        "error": "context_busy",
        "detail": "the conversation is busy with an earlier task",
    }
    assert held.task_id not in reply.text


async def test_a_bad_token_is_a_403(web) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    for headers in ({TOKEN: "mtk_wrong"}, {}):
        reply = await send(web, a, {"to": "ops/b", "text": "hi"}, headers=headers)
        assert reply.status_code == 403
        assert reply.headers["cache-control"] == NO_STORE


async def test_an_unknown_member_is_a_404(web) -> None:
    a = await join(web, "a")
    reply = await web.post(
        "/members/mbr_nope/send", json={"to": "ops/a", "text": "x"}, headers=auth(a)
    )
    assert reply.status_code == 404
    assert reply.headers["cache-control"] == NO_STORE


async def test_a_member_that_left_is_refused(web) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    left = await web.delete(f"/members/{a['member_key']}", headers=auth(a))
    assert left.status_code == 204
    reply = await send(web, a, {"to": "ops/b", "text": "hi"})
    assert reply.status_code == 403
    assert reply.headers["cache-control"] == NO_STORE


@pytest.mark.parametrize("text", ["", "   ", "\n\t"])
async def test_a_blank_text_is_a_400_with_a_fixed_text(web, text: str) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    reply = await send(web, a, {"to": "ops/b", "text": text})
    assert reply.status_code == 400
    assert reply.json() == {
        "error": "invalid_request",
        "detail": "text: Value error, text is not blank",
    }
    assert reply.headers["cache-control"] == NO_STORE


@pytest.mark.parametrize(
    "body",
    [
        {"to": "ops/b", "text": "hi", "extra" + SECRET: 1},
        {"to": "ops/b", "text": 5},
        {"text": "hi"},
        {"to": "ops/b"},
        {"to": ["ops/b" + SECRET], "text": "hi"},
        {"to": "ops/b", "text": "hi", "context_id": 5},
    ],
    ids=range(6),
)
async def test_a_bad_body_is_a_400_that_quotes_nothing(web, body) -> None:
    a, _b = await join(web, "a"), await join(web, "b")
    reply = await send(web, a, body)
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"
    assert SECRET not in reply.text and "extra" not in reply.text
    assert reply.headers["cache-control"] == NO_STORE


async def test_the_route_is_in_the_document(web) -> None:
    paths = (await web.get("/openapi.json")).json()["paths"]
    op = paths["/members/{member_key}/send"]["post"]
    assert {(p["name"], p["in"]) for p in op["parameters"]} >= {(TOKEN, "header")}
    assert {"200", "400", "403", "404", "503"} <= set(op["responses"])
