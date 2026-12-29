"""Sign-in at every door (AUTH-1, AUTH-2, AUTH-6), over HTTP through the ASGI app."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Inboxes, TaskRecords
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import CALLER
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, posts, serving
from tests.signin import TOKEN, Issuer, bearer, issuer_fixture  # noqa: F401
from tests.sockets import socket
from tests.test_a2a_stream import events
from tests.test_listen import listened, mail

pytestmark = pytest.mark.unit

SENT_NAME = "docs-sender"
MISSING = "tsk_" + "0" * 32
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "signin", "version": "1"},
    },
}
GET_TASK = {"jsonrpc": "2.0", "id": 1, "method": "GetTask", "params": {"id": MISSING}}
CARD = "/.well-known/agent-card.json"

# Every door AUTH-2 puts behind the bearer: (method, path, JSON body). The listen
# socket is outside sign-in, its grant its proof (MCP-43):
# ``test_the_listen_socket_needs_no_bearer`` holds it.
DOORS: list[tuple[str, str, dict[str, Any] | None]] = [
    ("POST", "/mcp", INITIALIZE),
    ("GET", CARD, None),
    ("GET", f"/agents/assistant{CARD}", None),
    ("GET", f"/agents/default/assistant{CARD}", None),
    ("GET", f"/agents/default/docs@claude{CARD}", None),
    ("GET", "/.well-known/ai-catalog.json", None),
    ("POST", "/a2a", GET_TASK),
    ("POST", "/agents/assistant/a2a", GET_TASK),
    ("POST", "/agents/default/assistant/a2a", GET_TASK),
    ("POST", "/agents/default/docs@claude/a2a", GET_TASK),
    ("GET", "/agents", None),
    ("POST", "/inbox/refuse", {"task_id": MISSING, "reason": "not for me"}),
]
IDS = [f"{method} {path}" for method, path, _ in DOORS]
SIGN_INS = ["token", "oidc", "both"]


def _config(sign_in: str | None, issuer: Issuer) -> dict[str, Any]:
    config: dict[str, Any] = {"backends": BACKENDS, "agents": AGENTS}
    if sign_in in ("token", "both"):
        config["auth"] = {"token": TOKEN}
    if sign_in in ("oidc", "both"):
        config["oidc"] = issuer.oidc()
    return config


def _bearers(sign_in: str, issuer: Issuer) -> list[str]:
    """The good bearers of ``sign_in``: with both, either gets in."""
    return {
        "token": [TOKEN],
        "oidc": [issuer.mint()],
        "both": [TOKEN, issuer.mint()],
    }[sign_in]


@asynccontextmanager
async def _web(app: QuickMCP) -> AsyncIterator[httpx2.AsyncClient]:
    """An HTTP client of ``app``, its lifespan running (``/mcp`` needs it)."""
    asgi = app.server.http_app()
    transport = httpx2.ASGITransport(app=asgi)
    async with (
        asgi.router.lifespan_context(asgi),
        httpx2.AsyncClient(transport=transport, base_url="http://test") as web,
    ):
        yield web


async def _knock(
    web: httpx2.AsyncClient,
    door: tuple[str, str, dict[str, Any] | None],
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    method, path, body = door
    sent = {
        "Accept": "application/json, text/event-stream",
        "A2A-Version": "1.0",
        "Hotline-Agent": SENT_NAME,
        **(headers or {}),
    }
    return await web.request(method, path, json=body, headers=sent)


async def _statuses(app: QuickMCP, headers: dict[str, str] | None) -> list[int]:
    async with _web(app) as web:
        return [(await _knock(web, door, headers)).status_code for door in DOORS]


@pytest.mark.parametrize("sign_in", SIGN_INS)
async def test_each_door_refuses_no_bearer(sign_in: str, issuer: Issuer) -> None:
    async with _web(create_app(_config(sign_in, issuer))) as web:
        for door, name in zip(DOORS, IDS, strict=True):
            for headers in ({}, bearer("wrong")):
                refused = await _knock(web, door, headers)
                assert refused.status_code == 401, name
                assert refused.headers["www-authenticate"].startswith("Bearer"), name
                assert "wrong" not in refused.text, name
                assert SENT_NAME not in refused.text, name


@pytest.mark.parametrize("sign_in", SIGN_INS)
async def test_each_door_lets_a_good_bearer_in(sign_in: str, issuer: Issuer) -> None:
    """A good bearer gets what the same request gets with sign-in off."""
    open_ = await _statuses(create_app(_config(None, issuer)), None)
    assert 401 not in open_
    for good in _bearers(sign_in, issuer):
        signed = await _statuses(create_app(_config(sign_in, issuer)), bearer(good))
        assert signed == open_


async def test_a_bearer_is_ignored_when_sign_in_is_off(issuer: Issuer) -> None:
    app = create_app(_config(None, issuer))
    assert await _statuses(app, bearer("junk")) == await _statuses(app, None)


async def test_health_documents_and_events_stay_open(issuer: Issuer) -> None:
    """kubed-mcp's probes and documents, and the events route (AUTH-2)."""
    async with _web(create_app(_config("both", issuer))) as web:
        for path in (
            "/health",
            "/started",
            "/ready",
            "/openapi.json",
            "/openapi.yaml",
            "/config.schema.json",
        ):
            assert (await web.get(path)).status_code == 200, path
        event = await web.post("/backends/main/events", json={})
    # The route's own refusal: this backend takes no events.
    assert event.status_code == 404
    assert event.json()["error"] != "unauthorized"


async def test_a_refused_card_fetch_makes_no_inbox(issuer: Issuer) -> None:
    app = create_app(_config("token", issuer))
    inboxes = await app.resolve(Inboxes)
    path = f"/agents/assistant{CARD}"
    async with _web(app) as web:
        refused = await web.get(path, headers={"Hotline-Agent": "docs"})
        assert refused.status_code == 401
        assert await inboxes.listing(DEFAULT_TENANT) == []
        admitted = await web.get(
            path, headers={"Hotline-Agent": "docs"} | bearer(TOKEN)
        )
        assert admitted.status_code == 200
        # The admin's identity on a card route: its subject part, client a2a.
        assert await inboxes.listing(DEFAULT_TENANT) == [
            "default/docs@6a36bdbf412c0c4c.a2a"
        ]


# The person on the task (AUTH-1, AUTH-7, DOM-8): each door that sends passes it.

ADMIN = {"subject": "admin", "username": "admin"}
ALICE = {"subject": "6b0f", "username": "alice"}
A2A_SENDS = ("SendMessage", "SendStreamingMessage")
SENDS = ("mcp", "mcp-task", *A2A_SENDS)


def _signed_in(engine: dict[str, Any], issuer: Issuer) -> QuickMCP:
    """An end-to-end app that takes the token and the issuer's JWTs."""
    return create_app(
        {**config(engine), "auth": {"token": TOKEN}, "oidc": issuer.oidc()}
    )


async def _sent(
    served: Served, door: str, headers: dict[str, str], to: str = "assistant"
) -> str:
    """The id of the task a send to ``to`` through ``door`` makes."""
    if door in A2A_SENDS:
        message = {"messageId": "m1", "role": "ROLE_USER", "parts": [{"text": "hi"}]}
        reply = await rpc(
            served.http,
            door,
            {"message": message},
            path=f"/agents/{to}/a2a",
            headers={"Hotline-Agent": CALLER, **headers},
        )
        # SendMessage's body is the task; a stream's first event is.
        [first, *_] = (
            events(reply) if door == "SendStreamingMessage" else [reply.json()]
        )
        return first["result"]["task"]["id"]
    args = {"to": to, "message": "hi"}
    if door == "mcp":
        async with served.mcp(headers, mode="legacy") as client:
            out = (await client.call_tool("send_message", args)).structured_content
    else:
        async with served.mcp(headers) as client:
            task = await call_tool_task(client, "send_message", args)
            out = (await task.result()).structured_content
    return out["task_id"]


async def _record(app: QuickMCP, task_id: str) -> Any:
    """The task as the store holds it, whoever its caller."""
    record = await (await app.resolve(TaskRecords)).get(DEFAULT_TENANT, task_id)
    assert record is not None
    return record


async def _sender(app: QuickMCP, task_id: str) -> dict[str, str] | None:
    record = await _record(app, task_id)
    return None if record.sender is None else record.sender.model_dump()


@pytest.mark.parametrize("door", SENDS)
async def test_each_door_records_the_sender(
    door: str, engine: dict[str, Any], issuer: Issuer
) -> None:
    app = _signed_in(engine, issuer)
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        by_token = await _sent(served, door, bearer(TOKEN))
        by_jwt = await _sent(served, door, bearer(issuer.mint()))
        got = [await _sender(app, by_token), await _sender(app, by_jwt)]
        callers = [(await _record(app, t)).caller for t in (by_token, by_jwt)]
    assert got == [ADMIN, ALICE]
    # The caller's identity (AUTH-3): the subject part of token:admin and of
    # oidc:6b0f, and the door's client (AUTH-4).
    client = "a2a" if door in A2A_SENDS else "other"
    assert callers == [
        f"default/{CALLER}@6a36bdbf412c0c4c.{client}",
        f"default/{CALLER}@4ada5ef49103e1ba.{client}",
    ]


async def test_a_jwt_without_a_user_name_records_its_sub(
    engine: dict[str, Any], issuer: Issuer
) -> None:
    app = _signed_in(engine, issuer)
    jwt = issuer.mint(claims={"preferred_username": None})
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        got = await _sender(app, await _sent(served, "mcp", bearer(jwt)))
    assert got == {"subject": "6b0f", "username": "6b0f"}


async def test_no_sign_in_records_no_sender(engine: dict[str, Any]) -> None:
    app = create_app(config(engine))
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        got = await _sender(app, await _sent(served, "mcp", {}))
        async with served.mcp({"Hotline-Agent": "docs"}) as client:
            me = json.loads((await client.read_resource(ME))[0].text)
    assert got is None
    assert me["sender"] is None


ME = "a2a://agents/_me"


async def test_me_shows_who_signed_in(engine: dict[str, Any], issuer: Issuer) -> None:
    """MCP-40: ``_me``'s ``sender`` is who signed in, with a name or without one."""
    app = _signed_in(engine, issuer)
    reads = (
        {**bearer(TOKEN), "Hotline-Agent": "docs"},
        {**bearer(issuer.mint()), "Hotline-Agent": "docs"},
        {**bearer(TOKEN), "Hotline-Agent": None},
    )
    got = []
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        for headers in reads:
            async with served.mcp(headers) as client:
                got.append(json.loads((await client.read_resource(ME))[0].text))
    assert [me["sender"] for me in got] == [ADMIN, ALICE, ADMIN]
    assert (got[0]["name"], "text" in got[0]) == ("docs", False)
    assert (got[2]["name"], "text" in got[2]) == (None, True)


# No token anywhere (AUTH-7): not stored, not sent to a backend, not logged.


@pytest.mark.parametrize("kind", ["token", "jwt"])
async def test_no_bearer_reaches_a_task_a_backend_or_a_log(
    kind: str,
    engine: dict[str, Any],
    issuer: Issuer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    good = TOKEN if kind == "token" else issuer.mint()
    refused = f"{good}-refused"
    base = config(engine)
    broken = {**base["backends"][0], "name": "broken"}
    broken["auth"] = {"type": "bearer", "token": "sk-wrong"}
    app = create_app(
        {
            **base,
            "backends": [*base["backends"], broken],
            "agents": [
                *base["agents"],
                {"name": "broken", "description": "Fails.", "backend": "broken"},
            ],
            "auth": {"token": TOKEN},
            "oidc": issuer.oidc(),
        }
    )
    caplog.set_level(logging.DEBUG)
    mock = OpenAIMock()
    async with serving(app, mock) as served, asyncio.timeout(ENDS):
        sent = [await _sent(served, door, bearer(good)) for door in SENDS]
        # Refused by its backend (a wrong key): a send that fails there.
        failed = await _sent(served, "mcp", bearer(good), to="broken")
        out = await served.http.get("/agents", headers=bearer(refused))
        records = [await _record(app, task_id) for task_id in sent]
        seen = posts(mock)

    assert out.status_code == 401
    assert (await _record(app, failed)).state == "failed"
    for record in records:
        assert good not in record.model_dump_json()
    # The four sends reach their backend with its own key; the last, the wrong one.
    keys = [post.headers["authorization"] for post in seen]
    assert keys == ["Bearer sk-test"] * len(SENDS) + ["Bearer sk-wrong"]
    for post in seen:
        assert good not in json.dumps([post.headers, post.json])
    logged = "\n".join([*caplog.messages, caplog.text])
    assert any(r.name.startswith("kubed.") for r in caplog.records)  # captured
    assert good not in logged
    assert refused not in logged


@pytest.mark.parametrize("sign_in", SIGN_INS)
async def test_the_listen_socket_needs_no_bearer(
    sign_in: str, engine: dict[str, Any], issuer: Issuer
) -> None:
    """AUTH-2, MCP-43: the socket opens with no bearer under every sign-in; only a
    live grant, read through sign-in, gets past its ``4001``."""
    signed = {
        k: v for k, v in _config(sign_in, issuer).items() if k in ("auth", "oidc")
    }
    app = create_app({**config(engine), **signed})
    good = bearer(_bearers(sign_in, issuer)[0])
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({"Hotline-Agent": "docs", **good}, mode="legacy") as docs,
        served.mcp({"Hotline-Agent": "alice", **good}, mode="legacy") as alice,
    ):
        async with socket(served.asgi, "/inbox/listen/default/lsn_" + "0" * 64) as ws:
            await ws.accepted()
            refused = await ws.closed()
        path = await listened(docs)
        async with socket(served.asgi, path) as ws:
            await ws.accepted()
            await ws.silent(0.2)
            await mail(alice)
            frame = await ws.text()
    assert refused[0] == 4001
    assert frame == "Mail from alice: read a2a://inbox/next until its message is null"
