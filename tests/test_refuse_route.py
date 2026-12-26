"""``POST /inbox/refuse`` (HTTP-6, MAIL-35) through the ASGI app. What a refusal does
to the task and its box is ``tests/test_refuse.py``'s."""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx2
import pytest

from kubed.hotline.domain import DEFAULT_TENANT, SendRequest
from kubed.hotline.hub import Hub

pytestmark = pytest.mark.unit

REASON = "not for me"
MISSING = "tsk_" + "0" * 32


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    """``hub`` is taken so Docket is the fake one: no test serves."""
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def mailed(web, hub: Hub, tenant: str = DEFAULT_TENANT) -> str:
    headers = {"Hotline-Tenant": tenant}
    joined = await web.post(
        "/members/register", json={"namespace": "ops", "name": "x"}, headers=headers
    )
    assert joined.status_code == 200, joined.text
    record = await hub.send(
        tenant, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    return record.task_id


async def test_refuse_answers_200_with_the_rejected_task(web, hub) -> None:
    task_id = await mailed(web, hub)
    reply = await web.post("/inbox/refuse", json={"task_id": task_id, "reason": REASON})
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"
    body = reply.json()
    assert body["task_id"] == task_id
    assert body["state"] == "rejected"
    assert body["agent"] == "ops/x"


@pytest.mark.parametrize(
    "body",
    [
        {"task_id": MISSING},
        {"task_id": MISSING, "reason": ""},
        {"task_id": MISSING, "reason": "secret-reason " * 80},
    ],
    ids=["missing", "empty", "1,001 characters or more"],
)
async def test_a_missing_empty_or_overlong_reason_is_400(web, body) -> None:
    reply = await web.post("/inbox/refuse", json=body)
    assert reply.status_code == 400
    assert reply.json()["error"] == "invalid_request"
    assert "reason" in reply.json()["detail"]
    assert "secret-reason" not in reply.text


async def test_an_unknown_task_is_404_and_an_ended_one_409(web, hub) -> None:
    for task_id in (MISSING, "not a key!"):
        gone = await web.post(
            "/inbox/refuse", json={"task_id": task_id, "reason": REASON}
        )
        assert gone.status_code == 404
        assert gone.json() == {"error": "not_found", "detail": "no such task"}
        assert "not a key" not in gone.text
        assert REASON not in gone.text
    task_id = await mailed(web, hub)
    first = await web.post("/inbox/refuse", json={"task_id": task_id, "reason": REASON})
    assert first.status_code == 200
    again = await web.post(
        "/inbox/refuse", json={"task_id": task_id, "reason": "second"}
    )
    assert again.status_code == 409
    assert again.json() == {
        "error": "task_terminal",
        "detail": "the task has ended",
    }
    assert "second" not in again.text


async def test_refuse_is_in_the_request_tenant(web, hub) -> None:
    task_id = await mailed(web, hub, tenant="a")
    ask = {"task_id": task_id, "reason": REASON}
    other = await web.post("/inbox/refuse", json=ask, headers={"Hotline-Tenant": "b"})
    assert other.status_code == 404
    own = await web.post("/inbox/refuse", json=ask, headers={"Hotline-Tenant": "a"})
    assert own.status_code == 200


async def test_any_admitted_caller_may_refuse(web, hub) -> None:
    first = await mailed(web, hub)
    anonymous = await web.post(
        "/inbox/refuse", json={"task_id": first, "reason": REASON}
    )
    assert anonymous.status_code == 200
    # A second message to the same box, refused by another agent's name.
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to="ops/x", message="again"), wait=0
    )
    other = await web.post(
        "/inbox/refuse",
        json={"task_id": record.task_id, "reason": REASON},
        headers={"Hotline-Agent": "ops/mallory"},
    )
    assert other.status_code == 200
