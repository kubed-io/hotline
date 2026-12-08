"""The members' HTTP control plane: register, heartbeat and DELETE (MBR-3, MBR-20,
MBR-21, MBR-22), through the ASGI app."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

import httpx2
import pytest
from kubed.mcp.store import Store, StoreConflict, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.domain.selection import SHAPE
from kubed.hotline.hub import Members
from kubed.hotline.hub import members as members_module

pytestmark = pytest.mark.unit

TOKEN = "Hotline-Member-Token"
BUSY = "Hotline's store is busy; try again."
SECRET = "secret"


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(members_module, "BACKOFF", (0,) * members_module.ATTEMPTS)


@pytest.fixture
async def web(app) -> AsyncIterator[httpx2.AsyncClient]:
    transport = httpx2.ASGITransport(app=app.server.http_app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def join(web, name: str = "code-245", **kw: Any) -> dict[str, str]:
    body = {"namespace": "selenium-flow", "name": name, **kw}
    reply = await web.post("/members/register", json=body)
    assert reply.status_code == 200, reply.text
    return reply.json()


def auth(joined: dict[str, str]) -> dict[str, str]:
    return {TOKEN: joined["member_token"]}


async def agent(web, name: str, status: str = "all") -> dict[str, Any] | None:
    listed = (await web.get("/agents", params={"status": status})).json()["agents"]
    return next((a for a in listed if a["name"].endswith(name)), None)


async def test_register_is_a_join_without_member_id(web) -> None:
    reply = await web.post(
        "/members/register",
        json={
            "namespace": "selenium-flow",
            "name": "code-245",
            "labels": {"role": "code"},
        },
    )
    assert reply.status_code == 200
    got = reply.json()
    assert got["address"] == "selenium-flow/code-245"
    assert got["member_key"].startswith("mbr_")
    assert got["member_token"].startswith("mtk_")
    listed = await web.get("/agents", params={"namespace": "selenium-flow"})
    names = [a for a in listed.json()["agents"] if a["status"] == "online"]
    assert len(names) == 1


async def test_register_takes_accepts(web, app) -> None:
    got = await join(web, accepts="label:team=party")
    members = await app.resolve(Members)
    found = await members.find(DEFAULT_TENANT, "selenium-flow", "code-245")
    assert found is not None
    assert found.record.member_key == got["member_key"]
    assert found.record.accepts == "label:team=party"


async def test_a_bad_accepts_is_400_naming_the_item_by_position(web) -> None:
    reply = await web.post(
        "/members/register",
        json={"namespace": "ops", "name": "a", "accepts": "ok,Bad"},
    )
    assert reply.status_code == 400
    assert reply.json() == {
        "error": "invalid_request",
        "detail": f"accepts: Value error, accepts item 2 {SHAPE}",
    }


async def test_register_with_member_id_derives_a_name(web) -> None:
    body = {
        "member_id": "claude:s1",
        "harness": "claude",
        "namespace": "ops",
        "title": "Fix it",
    }
    first = (await web.post("/members/register", json=body)).json()
    again = (await web.post("/members/register", json=body)).json()
    assert first["address"] == "ops/fix-it"
    assert again["member_key"] == first["member_key"]
    assert again["member_token"] != first["member_token"]


BAD: list[dict[str, Any]] = [
    {"namespace": "ops"},
    {"namespace": "ops", "name": "a", "alias": "b" + SECRET},
    {"namespace": "ops", "name": "Ops" + SECRET},
    {"namespace": "ops", "name": "a/b" + SECRET},
    {"namespace": "ops", "name": "a" * 65 + SECRET},
    {"namespace": "ops", "name": "a", "labels": {"k" + SECRET: 1}},
    {"namespace": "ops", "name": "a", "labels": {"bad key " + SECRET: "v"}},
    {"namespace": "ops", "name": "a", "labels": {"k": "v" * 300 + SECRET}},
    {"namespace": "ops", "name": "a", "status": "offline" + SECRET},
    {"namespace": "ops", "name": "a", "extra" + SECRET: 1},
    {"namespace": "ops", "name": "a", "title": 5},
    {"namespace": ["ops" + SECRET], "name": "a"},
    {
        "namespace": "ops",
        "member_id": "claude:s " + SECRET,
        "harness": "claude",
    },
    {"member_id": "x:" + SECRET, "harness": "claude", "namespace": "ops"},
]


@pytest.mark.parametrize("body", BAD, ids=range(len(BAD)))
async def test_a_bad_registration_is_a_400_that_quotes_nothing(web, body) -> None:
    reply = await web.post("/members/register", json=body)
    assert reply.status_code == 400
    assert set(reply.json()) == {"error", "detail"}
    assert reply.json()["error"] == "invalid_request"
    assert SECRET not in reply.text
    assert "extra" not in reply.text


@pytest.mark.parametrize("raw", [b"not json " + SECRET.encode(), b"[1, 2]", b""])
async def test_a_body_that_is_not_an_object_is_a_400(web, raw) -> None:
    reply = await web.post(
        "/members/register", content=raw, headers={"content-type": "application/json"}
    )
    assert reply.status_code == 400
    assert SECRET not in reply.text
    got = await join(web)
    beat = await web.post(
        f"/members/{got['member_key']}/heartbeat", content=raw, headers=auth(got)
    )
    # An empty heartbeat is a bare presence refresh; anything else must be an object.
    assert beat.status_code == (204 if not raw else 400)
    assert SECRET not in beat.text


async def test_a_bad_heartbeat_body_is_a_400_that_quotes_nothing(web) -> None:
    got = await join(web)
    for body in ({"status": "offline" + SECRET}, {"nope" + SECRET: 1}):
        reply = await web.post(
            f"/members/{got['member_key']}/heartbeat", json=body, headers=auth(got)
        )
        assert reply.status_code == 400
        assert SECRET not in reply.text


async def test_a_heartbeat_checks_the_token_before_the_body(web) -> None:
    """An unauthenticated caller learns nothing from the body's check (#53)."""
    got = await join(web)
    key, unknown = got["member_key"], "mbr_" + "0" * 32
    for body in (b"not json", b'{"status": "offline"}'):
        for path, headers, status in (
            (f"/members/{key}/heartbeat", {}, 403),
            (f"/members/{key}/heartbeat", {TOKEN: "mtk_wrong"}, 403),
            (f"/members/{unknown}/heartbeat", auth(got), 404),
        ):
            reply = await web.post(path, content=body, headers=headers)
            assert reply.status_code == status, (body, path, headers)
        mine = await web.post(
            f"/members/{key}/heartbeat", content=body, headers=auth(got)
        )
        assert mine.status_code == 400, body


async def test_a_taken_name_is_a_409(web) -> None:
    configured = await web.post(
        "/members/register", json={"namespace": "default", "name": "assistant"}
    )
    assert configured.status_code == 409
    await web.post(
        "/members/register",
        json={
            "member_id": "claude:a",
            "harness": "claude",
            "namespace": "ops",
            "alias": "mine",
        },
    )
    other = await web.post(
        "/members/register",
        json={
            "member_id": "claude:b",
            "harness": "claude",
            "namespace": "ops",
            "alias": "mine",
        },
    )
    assert other.status_code == 409
    assert other.json()["error"] == "conflict"


async def test_a_member_id_bound_to_a_joined_member_is_a_409(web) -> None:
    got = await join(web)
    beat = await web.post(
        f"/members/{got['member_key']}/heartbeat",
        json={"member_id": "claude:s9"},
        headers=auth(got),
    )
    assert beat.status_code == 204
    again = await web.post(
        "/members/register",
        json={"member_id": "claude:s9", "harness": "claude", "namespace": "ops"},
    )
    assert again.status_code == 409


async def test_heartbeat_needs_the_current_token(web) -> None:
    got = await join(web)
    url = f"/members/{got['member_key']}/heartbeat"
    assert (await web.post(url, json={})).status_code == 403
    assert (
        await web.post(url, json={}, headers={TOKEN: "mtk_wrong"})
    ).status_code == 403
    assert (await web.post(url, json={}, headers={TOKEN: ""})).status_code == 403
    ok = await web.post(url, json={}, headers=auth(got))
    assert (ok.status_code, ok.content) == (204, b"")
    gone = await web.post(
        "/members/mbr_" + "0" * 32 + "/heartbeat", json={}, headers=auth(got)
    )
    assert gone.status_code == 404
    taken = await join(web)
    assert (await web.post(url, json={}, headers=auth(got))).status_code == 403
    assert (await web.post(url, json={}, headers=auth(taken))).status_code == 204


async def test_the_token_never_travels_in_authorization(web) -> None:
    got = await join(web)
    reply = await web.post(
        f"/members/{got['member_key']}/heartbeat",
        json={},
        headers={"Authorization": f"Bearer {got['member_token']}"},
    )
    assert reply.status_code == 403


async def test_heartbeat_updates_title_status_and_binds(web) -> None:
    got = await join(web)
    url = f"/members/{got['member_key']}/heartbeat"
    reply = await web.post(
        url, json={"title": "T", "status": "busy"}, headers=auth(got)
    )
    assert reply.status_code == 204
    card = await agent(web, "code-245")
    assert card is not None and card["status"] == "busy"
    bound = await web.post(url, json={"member_id": "claude:s9"}, headers=auth(got))
    assert bound.status_code == 204
    other = await join(web, name="code-246")
    clash = await web.post(
        f"/members/{other['member_key']}/heartbeat",
        json={"member_id": "claude:s9"},
        headers=auth(other),
    )
    assert clash.status_code == 409


async def test_leave(web) -> None:
    got = await join(web)
    url = f"/members/{got['member_key']}"
    assert (await web.delete(url)).status_code == 403
    gone = await web.delete(url, headers=auth(got))
    assert (gone.status_code, gone.content) == (204, b"")
    card = await agent(web, "code-245")
    assert card is not None and card["status"] == "offline"
    beat = await web.post(f"{url}/heartbeat", json={}, headers=auth(got))
    assert beat.status_code == 403
    assert (
        await web.delete("/members/mbr_" + "0" * 32, headers=auth(got))
    ).status_code == 404


async def test_a_second_leave_is_a_204(web) -> None:
    got = await join(web)
    url = f"/members/{got['member_key']}"
    assert (await web.delete(url, headers=auth(got))).status_code == 204
    assert (await web.delete(url, headers=auth(got))).status_code == 204
    assert (await web.delete(url, headers={TOKEN: "mtk_wrong"})).status_code == 403


@pytest.mark.parametrize(
    "fail",
    [StoreConflict("key hotline:secret"), StoreUnavailable("redis at 10.0.0.1 down")],
    ids=["conflict", "unavailable"],
)
async def test_a_store_failure_is_a_503_with_a_fixed_text(
    web, monkeypatch: pytest.MonkeyPatch, fail: Exception
) -> None:
    got = await join(web)

    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise fail

    monkeypatch.setattr(Store, "update", boom)
    calls = [
        web.post("/members/register", json={"namespace": "ops", "name": "x"}),
        web.post(
            f"/members/{got['member_key']}/heartbeat",
            json={"title": "t"},
            headers=auth(got),
        ),
        web.delete(f"/members/{got['member_key']}", headers=auth(got)),
    ]
    for call in calls:
        reply = await call
        assert reply.status_code == 503
        assert reply.json() == {"error": "unavailable", "detail": BUSY}
        assert "secret" not in reply.text and "10.0.0.1" not in reply.text


async def test_every_members_route_is_in_the_document_with_a_4xx(web) -> None:
    paths = (await web.get("/openapi.json")).json()["paths"]
    register = paths["/members/register"]["post"]
    beat = paths["/members/{member_key}/heartbeat"]["post"]
    leave = paths["/members/{member_key}"]["delete"]
    for op in (register, beat, leave):
        assert any(c.startswith("4") for c in op["responses"])
        assert "503" in op["responses"]
    for op in (beat, leave):
        given = {(p["name"], p["in"]) for p in op["parameters"]}
        assert (TOKEN, "header") in given
        assert "204" in op["responses"]


async def test_the_token_is_never_logged(web, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    got = await join(web)
    url = f"/members/{got['member_key']}/heartbeat"
    await web.post(url, json={}, headers=auth(got))
    await web.post(url, json={}, headers={TOKEN: "mtk_wrong"})
    await web.delete(f"/members/{got['member_key']}", headers=auth(got))
    token = got["member_token"]
    assert all(token not in r.getMessage() for r in caplog.records)
    assert all(token not in str(r.__dict__) for r in caplog.records)


@pytest.mark.parametrize("key", ["a b", "%00", "k" * 5000, "mbr_" + "a" * 31])
async def test_a_malformed_member_key_is_a_404(web, key: str) -> None:
    got = await join(web)
    for reply in (
        await web.delete(f"/members/{key}", headers=auth(got)),
        await web.post(f"/members/{key}/heartbeat", json={}, headers=auth(got)),
    ):
        assert reply.status_code == 404
        assert reply.json() == {"error": "not_found", "detail": "no such member"}


async def test_a_deeply_nested_body_is_a_400(web) -> None:
    got = await join(web)
    deep = b"[" * 200000
    for url, headers in (
        ("/members/register", {}),
        (f"/members/{got['member_key']}/heartbeat", auth(got)),
    ):
        reply = await web.post(url, content=deep, headers=headers)
        assert reply.status_code == 400


async def test_the_token_answer_is_no_store(web) -> None:
    reply = await web.post(
        "/members/register", json={"namespace": "ops", "name": "code-1"}
    )
    assert reply.status_code == 200
    assert reply.headers["cache-control"] == "no-store"


# --- Tenants (TNT-7, MBR-20, HTTP-2) ---

TENANT = "Hotline-Tenant"
BAD_TENANT = "Work" + SECRET


async def test_register_is_in_the_requests_tenant(web) -> None:
    body = {"namespace": "ops", "name": "w"}
    by_header = await web.post("/members/register", json=body, headers={TENANT: "work"})
    by_query = await web.post(
        "/members/register", json={**body, "name": "q"}, params={"tenant": "work"}
    )
    assert by_header.status_code == by_query.status_code == 200
    listed = (
        await web.get("/agents", headers={TENANT: "work"}, params={"namespace": "ops"})
    ).json()["agents"]
    assert sorted(a["name"] for a in listed) == ["q", "w"]
    assert (await web.get("/agents", params={"namespace": "ops"})).json() == {
        "agents": []
    }
    refused = await web.post("/members/register", json={**body, "tenant": "work"})
    assert refused.status_code == 400
    assert refused.json()["error"] == "invalid_request"


async def test_member_routes_in_the_wrong_tenant_are_not_found(web) -> None:
    got = (
        await web.post(
            "/members/register",
            json={"namespace": "ops", "name": "w"},
            headers={TENANT: "work"},
        )
    ).json()
    unknown = await web.delete(
        "/members/mbr_" + "0" * 32, headers={TOKEN: got["member_token"]}
    )
    base = f"/members/{got['member_key']}"
    calls = [
        ("POST", f"{base}/heartbeat", {}),
        ("DELETE", base, None),
        ("POST", f"{base}/inbox/take", {}),
        ("POST", f"{base}/inbox/ack", {"ids": ["x"]}),
        ("POST", f"{base}/send", {"to": "assistant", "text": "hi"}),
    ]
    for other in ({TENANT: "personal"}, {}):
        for method, path, body in calls:
            headers = {TOKEN: got["member_token"], **other}
            reply = await web.request(method, path, json=body, headers=headers)
            assert reply.status_code == 404, (method, path)
            assert (
                reply.json()
                == unknown.json()
                == {
                    "error": "not_found",
                    "detail": "no such member",
                }
            )


@pytest.mark.parametrize(
    "method,path",
    [
        ("POST", "/members/register"),
        ("POST", "/members/mbr_x/heartbeat"),
        ("DELETE", "/members/mbr_x"),
        ("POST", "/members/mbr_x/inbox/take"),
        ("POST", "/members/mbr_x/inbox/ack"),
        ("POST", "/members/mbr_x/send"),
        ("GET", "/agents"),
    ],
)
async def test_a_bad_tenant_is_a_400_that_quotes_nothing(web, method, path) -> None:
    body = {"namespace": "ops", "name": "a", "ids": ["x"], "to": "a", "text": "t"}
    for how in ({"headers": {TENANT: BAD_TENANT}}, {"params": {"tenant": BAD_TENANT}}):
        reply = await web.request(
            method, path, json=body if method != "GET" else None, **how
        )
        assert reply.status_code == 400, (path, how)
        assert reply.json()["error"] == "invalid_request"
        assert BAD_TENANT not in reply.text and SECRET not in reply.text
        assert "Hotline-Tenant" in reply.json()["detail"]


async def test_agents_route_lists_one_tenant(web) -> None:
    for tenant, name in (("work", "w"), ("personal", "p"), ("default", "d")):
        await web.post(
            "/members/register",
            json={"namespace": "ops", "name": name},
            headers={TENANT: tenant},
        )

    async def listed(headers: dict[str, str]) -> list[str]:
        reply = await web.get("/agents", headers=headers, params={"namespace": "ops"})
        return [a["name"] for a in reply.json()["agents"]]

    assert await listed({TENANT: "work"}) == ["w"]
    assert await listed({TENANT: "personal"}) == ["p"]
    assert await listed({}) == ["d"]
    assert await listed({TENANT: "default"}) == ["d"]
