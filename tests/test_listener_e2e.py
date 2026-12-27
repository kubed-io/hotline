"""End to end, a covered name is its listener's (MAIL-26, CFG-19, MCP-41, AUTH-3): the
listener is one caller under it whatever its client, and any other subject, the admin
included, is refused at every door and touches no inbox. The real composition, its
lifespan and Docket worker, the webhook reaching ``OpenAIMock``, and a real OIDC
issuer; nothing inside Hotline is faked."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import ToolError

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Inboxes
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving, stored
from tests.signin import TOKEN, Issuer, bearer, issuer_fixture  # noqa: F401
from tests.test_callers_e2e import CARD, a2a, inbox, jwt, mail, message
from tests.test_library import miss

pytestmark = pytest.mark.unit

T = DEFAULT_TENANT
ME = "a2a://agents/_me"
# MCP-41's words for a covered name, verbatim from the spec.
NOT_LISTENER = (
    "This name belongs to the listener of a notifier that covers it. Give this "
    "connection a name of its own in its Hotline-Agent header (HOTLINE_AGENT over "
    "stdio), then reconnect. A listener is named by its subject: a2a://agents/_me "
    "shows yours in sender."
)


def app_of(engine: dict[str, Any], issuer: Issuer) -> Any:
    """``jobs/*`` is dana's (``6b0f``), ``jobs/shared`` erin's too (``7c1e``): a
    listener of any covering entry passes; ``jobs/boss`` the server token's admin's
    too. A listener is a ``sub``, never a user name (CFG-19)."""
    hook = {"kind": "webhook", "url": "https://hooks.example.com/notify"}
    return create_app(
        {
            **config(engine),
            "auth": {"token": TOKEN},
            "oidc": issuer.oidc(),
            "notifiers": [
                {**hook, "addresses": "jobs/*", "listener": "6b0f"},
                {**hook, "addresses": "jobs/shared", "listener": "7c1e"},
                {**hook, "addresses": "jobs/boss", "listener": "admin"},
            ],
        }
    )


def under(name: str, client: str, who: dict[str, str]) -> dict[str, str]:
    return {"Hotline-Agent": name, "Hotline-Client": client, **who}


ADMIN = bearer(TOKEN)


def impostors(issuer: Issuer) -> list[tuple[str, dict[str, str]]]:
    """Who passes a listener by user name and no more (MAIL-26): a JWT whose user name
    is dana's listener, ``6b0f``, with another ``sub``; one named ``admin``, under the
    server token's admin's. A JWT whose ``sub`` is ``admin`` never signs in: kubed-mcp
    reserves it."""
    dana = {"preferred_username": "6b0f"}
    admin = {"preferred_username": "admin"}
    return [
        ("jobs/x", bearer(issuer.mint(subject="9d2a", claims=dana))),
        ("jobs/boss", bearer(issuer.mint(subject="5e1d", claims=admin))),
    ]


def strangers(issuer: Issuer) -> list[tuple[str, dict[str, str]]]:
    """Every subject that isn't the listener of the name it asks under: erin, the
    admin, and the impostors."""
    return [
        ("jobs/x", jwt(issuer, "erin")),
        ("jobs/x", ADMIN),
        *impostors(issuer),
    ]


async def me(client: Any) -> dict[str, Any]:
    return json.loads((await client.read_resource(ME))[0].text)


async def test_the_listener_reads_its_covered_name_from_two_clients(
    engine, issuer: Issuer
) -> None:
    app = app_of(engine, issuer)
    dana = jwt(issuer, "dana")
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(under("jobs/x", "claude", dana), mode="legacy") as claude,
        served.mcp(under("jobs/x", "antigravity", dana), mode="legacy") as other,
        served.mcp(under("jobs/shared", "claude", jwt(issuer, "erin"))) as erin,
        served.mcp(under("jobs/boss", "claude", ADMIN)) as admin,
        served.mcp({"Hotline-Agent": "ci", **dana}, mode="legacy") as ci,
    ):
        sent = await mail(ci, "jobs/x", "hi")
        boxes = await inbox(claude), await inbox(other)
        mine, shared, boss = await me(claude), await me(erin), await me(admin)
        listed = await (await app.resolve(Inboxes)).listing(T)
    assert boxes == ([sent], [sent])
    assert (mine["name"], mine["address"], mine["waiting"]) == ("jobs/x", "jobs/x", 1)
    assert (shared["name"], shared["address"]) == ("jobs/shared", "jobs/shared")
    assert boss["name"] == "jobs/boss"
    assert sorted(a for a in listed if a.startswith("jobs/")) == [
        "jobs/boss",
        "jobs/shared",
        "jobs/x",
    ]


async def test_the_listener_sends_under_its_covered_name_from_two_clients(
    engine, issuer: Issuer
) -> None:
    """MAIL-26: a legacy client's send (path B) and a tasks client's MCP task (path
    A, whose worker reads the carried sender) both run, as the one plain caller."""
    app = app_of(engine, issuer)
    dana = jwt(issuer, "dana")
    sent = {"to": "assistant", "message": "hi"}
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(under("jobs/x", "claude", dana), mode="legacy") as legacy,
        served.mcp(under("jobs/x", "antigravity", dana)) as tasks,
    ):
        direct = (await legacy.call_tool("send_message", sent)).structured_content
        task = await call_tool_task(tasks, "send_message", sent)
        held = (await task.result()).structured_content
        records = [await stored(app, t["task_id"], "jobs/x") for t in (direct, held)]
    assert (direct["state"], held["state"]) == ("completed", "completed")
    assert [r.caller for r in records] == ["jobs/x", "jobs/x"]


async def test_another_subject_cannot_send_under_a_covered_name(
    engine, issuer: Issuer
) -> None:
    """MCP-41: erin, the admin and the impostors, on ``send_message`` and
    ``cancel_task``."""
    app = app_of(engine, issuer)
    refused: list[str] = []
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        for name, who in strangers(issuer):
            async with served.mcp(under(name, "claude", who), mode="legacy") as c:
                for tool, arguments in (
                    ("send_message", {"to": "assistant", "message": "hi"}),
                    ("cancel_task", {"task_id": "tsk_1"}),
                ):
                    with pytest.raises(ToolError) as error:
                        await c.call_tool(tool, arguments)
                    refused.append(str(error.value))
    assert refused == [NOT_LISTENER] * 8


async def test_the_admin_cannot_read_a_covered_name(engine, issuer: Issuer) -> None:
    """The plain miss for the admin and dana's impostor, and the message stays for
    the listener."""
    app = app_of(engine, issuer)
    impostor = impostors(issuer)[0][1]
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp({"Hotline-Agent": "ci", **ADMIN}, mode="legacy") as ci,
        served.mcp(under("jobs/x", "claude", ADMIN), mode="legacy") as admin,
        served.mcp(under("jobs/x", "claude", impostor), mode="legacy") as named,
        served.mcp(under("jobs/x", "claude", jwt(issuer, "dana"))) as dana,
    ):
        sent = await mail(ci, "jobs/x", "hi")
        missed = [
            (await miss(client, uri)).message
            for client in (admin, named)
            for uri in ("a2a://inbox/_index.json", f"a2a://inbox/{sent}")
        ]
        kept = await inbox(dana)
    assert missed == 2 * [
        "Resource not found: 'a2a://inbox/_index.json'",
        f"Resource not found: 'a2a://inbox/{sent}'",
    ]
    assert kept == [sent]


async def test_me_under_a_covered_name_of_another_subject(
    engine, issuer: Issuer
) -> None:
    """MCP-40: as a connection with no name, with the covered name's words."""
    app = app_of(engine, issuer)
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(under("jobs/x", "claude", jwt(issuer, "erin"))) as erin,
    ):
        read = await me(erin)
    assert read == {
        "tenant": "default",
        "name": None,
        "address": None,
        "sender": {"subject": "7c1e", "username": "erin"},
        "waiting": 0,
        "text": NOT_LISTENER,
    }


async def test_a_refused_caller_touches_no_inbox(engine, issuer: Issuer) -> None:
    """MAIL-23 and MAIL-26: every stranger's MCP and A2A requests under a covered
    name nobody has used make no inbox."""
    app = app_of(engine, issuer)
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        for name, who in strangers(issuer):
            async with served.mcp(under(name, "claude", who)) as client:
                await client.list_tools()
                await me(client)
                await miss(client, "a2a://inbox/_index.json")
            await served.http.get(
                f"/agents/assistant{CARD}", headers={"Hotline-Agent": name, **who}
            )
            await a2a(
                served,
                "/agents/assistant/a2a",
                "ListTasks",
                {},
                **{"Hotline-Agent": name, **who},
            )
        listed = await (await app.resolve(Inboxes)).listing(T)
    assert listed == []


async def test_a2a_under_a_covered_name_is_invalid_params(
    engine, issuer: Issuer
) -> None:
    """MCP-41 on A2A: ``-32602`` with the same words, for erin and the impostors; a
    card fetch reads the name for nothing, so it is served."""
    app = app_of(engine, issuer)
    asking = [("jobs/x", jwt(issuer, "erin")), *impostors(issuer)]
    errors = []
    async with serving(app, OpenAIMock()) as served, asyncio.timeout(ENDS):
        for name, who in asking:
            headers = {"Hotline-Agent": name, **who}
            sent = await a2a(
                served, "/agents/assistant/a2a", "SendMessage", message("hi"), **headers
            )
            errors.append(sent.json()["error"])
        card = await served.http.get(
            f"/agents/assistant{CARD}", headers={"Hotline-Agent": "jobs/x", **who}
        )
    assert errors == [{"code": -32602, "message": NOT_LISTENER}] * 3
    assert card.status_code == 200
