"""``POST /inbox/refuse`` (HTTP-6, MAIL-35) through the ASGI app. What a refusal does
to the task and its box is ``tests/test_refuse.py``'s."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest

from kubed.hotline.caller import Caller
from kubed.hotline.domain import DEFAULT_TENANT, SendRequest, TaskState
from kubed.hotline.hub import Hub, Inboxes
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS, covering
from tests.fakes import docketed
from tests.signin import TOKEN, Issuer, bearer, issuer_fixture  # noqa: F401

pytestmark = pytest.mark.unit

REASON = "not for me"
MISSING = "tsk_" + "0" * 32


@pytest.fixture
async def web(app, hub: Hub) -> AsyncIterator[httpx2.AsyncClient]:
    """``hub`` is taken so Docket is the fake one: no test serves."""
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def mailed(app, hub: Hub, tenant: str = DEFAULT_TENANT) -> str:
    await (await app.resolve(Inboxes)).touch(tenant, "ops/x")
    record = await hub.send(
        tenant, "alice", SendRequest(to="ops/x", message="hi"), wait=0
    )
    return record.task_id


async def test_refuse_answers_200_with_the_rejected_task(web, app, hub) -> None:
    task_id = await mailed(app, hub)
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


async def test_an_unknown_task_is_404_and_an_ended_one_409(web, app, hub) -> None:
    for task_id in (MISSING, "not a key!"):
        gone = await web.post(
            "/inbox/refuse", json={"task_id": task_id, "reason": REASON}
        )
        assert gone.status_code == 404
        assert gone.json() == {"error": "not_found", "detail": "no such task"}
        assert "not a key" not in gone.text
        assert REASON not in gone.text
    task_id = await mailed(app, hub)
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


async def test_refuse_is_in_the_request_tenant(web, app, hub) -> None:
    task_id = await mailed(app, hub, tenant="a")
    ask = {"task_id": task_id, "reason": REASON}
    other = await web.post("/inbox/refuse", json=ask, headers={"Hotline-Tenant": "b"})
    assert other.status_code == 404
    own = await web.post("/inbox/refuse", json=ask, headers={"Hotline-Tenant": "a"})
    assert own.status_code == 200


async def test_without_auth_anyone_refuses(web, app, hub) -> None:
    """With no auth there is one subject (AUTH-3): any name, any client, or none."""
    await hub.touch(
        DEFAULT_TENANT, Caller(agent="ops/x@.claude", tenant=DEFAULT_TENANT)
    )
    tasks = [await sent(hub, "ops/x") for _ in range(3)]
    asks = [
        {},
        {"Hotline-Agent": "ops/mallory", "Hotline-Client": "codex"},
        {"Hotline-Agent": "Not A Name!"},
    ]
    statuses = [
        (await refuse(web, task_id, headers)).status_code
        for task_id, headers in zip(tasks, asks, strict=True)
    ]
    assert statuses == [200, 200, 200]


# Who may refuse (MAIL-35, HTTP-6, AUTH-5, AUTH-6), signed in: dana (sub 6b0f) and
# erin (sub 7c1e) from the issuer, the admin from the server token.

NOT_FOUND = {"error": "not_found", "detail": "no such task"}
ADMIN = bearer(TOKEN)


def dana(issuer: Issuer) -> dict[str, str]:
    return bearer(issuer.mint(subject="6b0f", claims={"preferred_username": "dana"}))


def erin(issuer: Issuer) -> dict[str, str]:
    return bearer(issuer.mint(subject="7c1e", claims={"preferred_username": "erin"}))


@asynccontextmanager
async def signed_in(
    engine: dict[str, Any], issuer: Issuer | None
) -> AsyncIterator[tuple[httpx2.AsyncClient, Hub]]:
    """An app behind the token and the issuer, where ``jobs/*`` is covered with dana
    (``6b0f``) its listener and ``boss/*`` with the server token's admin (MAIL-26);
    behind the token alone with no issuer. Its web client and its hub, Docket
    faked."""
    signs: dict[str, Any] = {"auth": {"token": TOKEN}}
    if issuer is not None:
        signs |= {
            "oidc": issuer.oidc(),
            "notifiers": [
                {**covering("jobs")[0], "listener": "6b0f"},
                {**covering("boss")[0], "listener": "admin"},
            ],
        }
    app = create_app({**engine, "backends": BACKENDS, "agents": AGENTS, **signs})
    docketed(app)
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as web:
        yield web, await app.resolve(Hub)


async def sent(hub: Hub, to: str) -> str:
    record = await hub.send(
        DEFAULT_TENANT, "alice", SendRequest(to=to, message="hi"), wait=0
    )
    return record.task_id


async def refuse(
    web: httpx2.AsyncClient, task_id: str, headers: dict[str, str]
) -> httpx2.Response:
    return await web.post(
        "/inbox/refuse", json={"task_id": task_id, "reason": REASON}, headers=headers
    )


async def danas_inbox(web: httpx2.AsyncClient, issuer: Issuer) -> None:
    """dana's inbox under ``ops/x``, made by a card fetch: its client is ``a2a``."""
    fetched = await web.get(
        "/agents/assistant/.well-known/agent-card.json",
        headers={"Hotline-Agent": "ops/x", **dana(issuer)},
    )
    assert fetched.status_code == 200


async def test_another_subject_cannot_refuse(engine, issuer: Issuer) -> None:
    """``404`` as for no task, even once the task has ended (never ``409``)."""
    async with signed_in(engine, issuer) as (web, hub):
        await danas_inbox(web, issuer)
        task_id = await sent(hub, "ops/x")
        refused = await refuse(web, task_id, erin(issuer))
        assert (refused.status_code, refused.json()) == (404, NOT_FOUND)
        stored = await hub.get(DEFAULT_TENANT, "alice", task_id)
        assert stored.state == TaskState.SUBMITTED
        await hub.cancel(DEFAULT_TENANT, "alice", task_id)
        ended = await refuse(web, task_id, erin(issuer))
    assert (ended.status_code, ended.json()) == (404, NOT_FOUND)


async def test_the_inboxs_own_subject_refuses_from_any_client(
    engine, issuer: Issuer
) -> None:
    """The refusal needs no name: no ``Hotline-Agent``, another client, or a bad
    one (HTTP-6)."""
    async with signed_in(engine, issuer) as (web, hub):
        await danas_inbox(web, issuer)
        tasks = [await sent(hub, "ops/x") for _ in range(2)]
        plain = await refuse(
            web, tasks[0], {"Hotline-Client": "claude", **dana(issuer)}
        )
        bad = await refuse(
            web, tasks[1], {"Hotline-Agent": "Not A Name!", **dana(issuer)}
        )
    assert (plain.status_code, plain.json()["state"]) == (200, "rejected")
    assert (bad.status_code, bad.json()["state"]) == (200, "rejected")


async def test_the_admin_refuses_any_message(engine, issuer: Issuer) -> None:
    """AUTH-6: the token's admin refuses mail in another subject's inbox; with the
    token alone, in an inbox another connection made."""
    async with signed_in(engine, issuer) as (web, hub):
        await danas_inbox(web, issuer)
        task_id = await sent(hub, "ops/x")
        reply = await refuse(web, task_id, ADMIN)
    assert (reply.status_code, reply.json()["state"]) == (200, "rejected")
    async with signed_in(engine, None) as (web, hub):
        made = await web.get(
            "/agents/assistant/.well-known/agent-card.json",
            headers={"Hotline-Agent": "ops/y", **ADMIN},
        )
        assert made.status_code == 200
        task_id = await sent(hub, "ops/y")
        reply = await refuse(web, task_id, ADMIN)
    assert (reply.status_code, reply.json()["state"]) == (200, "rejected")


async def test_a_covered_box_is_refused_by_its_listener_or_the_admin(
    engine, issuer: Issuer
) -> None:
    """A listener is its ``sub`` (CFG-19): a JWT named ``6b0f``, dana's listener, with
    another ``sub``, and one named ``admin`` under the token's admin's names, are
    anyone else; one whose ``sub`` is ``admin`` never signs in (kubed-mcp reserves
    it)."""
    impostor = bearer(
        issuer.mint(subject="9d2a", claims={"preferred_username": "6b0f"})
    )
    named_admin = {"preferred_username": "admin"}
    jwt_admin = bearer(issuer.mint(subject="5e1d", claims=named_admin))
    sub_admin = bearer(issuer.mint(subject="admin", claims=named_admin))
    async with signed_in(engine, issuer) as (web, hub):
        tasks = [await sent(hub, "jobs/x") for _ in range(2)]
        boss = await sent(hub, "boss/x")
        others = [
            await refuse(web, tasks[0], erin(issuer)),
            await refuse(web, tasks[0], impostor),
            await refuse(web, boss, jwt_admin),
        ]
        unsigned = await refuse(web, boss, sub_admin)
        listener = await refuse(web, tasks[0], dana(issuer))
        admin = await refuse(web, tasks[1], ADMIN)
    assert [(o.status_code, o.json()) for o in others] == [(404, NOT_FOUND)] * 3
    assert unsigned.status_code == 401
    assert (listener.status_code, listener.json()["state"]) == (200, "rejected")
    assert (admin.status_code, admin.json()["state"]) == (200, "rejected")
