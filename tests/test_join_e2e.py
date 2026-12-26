"""``join`` and ``leave`` over MCP, end to end (MBR-24, MBR-25, MCP-4, MCP-6): the real
composition, its lifespan and Docket worker. A session joins by its ``member_id``,
gets its member back on every join, and leaves offline with its record kept. Nothing
inside Hotline is faked, and no backend is reached: mail runs no turn. Takes
``engine``."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from fastmcp_tasks.client import call_tool_task
from kubed.mcp.logs import HELD_LOGGERS
from kubed.mcp.protocol import MCPError
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, TOOL_NAME, Registration
from kubed.hotline.hub import MemberRecords, Members, TaskRecords
from kubed.hotline.hub import members as members_module
from kubed.hotline.hub.member_records import presence_key
from kubed.hotline.hub.members import BOUND
from kubed.hotline.hub.notifications import Notifications
from kubed.hotline.main import create_app
from kubed.hotline.views import MessageView
from tests import member_setup
from tests.conftest import covering
from tests.fakes import CALLER
from tests.mock_backends import OpenAIMock
from tests.served import AGENTS, ENDS, config, serving

SECRET_URL = "redis://user:pass@db:6379"
OFF = {"Hotline-Tasks": "off"}
# The test's own MCP client, which logs every message it sends at DEBUG.
CLIENT_LOGGERS = ("mcp.client", "fastmcp.client")
# FastMCP's DEBUG line of every call's arguments, which kubed-mcp holds at INFO in a
# served app (its HELD_LOGGERS). A test configures no logging, so the hold isn't
# applied here, and the line shows whenever another test left the logger open.
ARGUMENTS_LOGGER = "fastmcp.server.mixins.mcp_operations"

pytestmark = pytest.mark.unit

SKILL = "skill://hotline/hotline/SKILL.md"
# The tools as a text names them (`join`, `join(namespace)`) and the argument: the
# plain words stay free for prose ("an input you leave out").
NAMES_A_MEMBER_TOOL = re.compile(r"`(join|leave)\b|\bmember_id\b")


def build(
    engine: dict[str, Any],
    members: dict[str, Any] | None = None,
    notifiers: list[dict[str, Any]] | None = None,
    mail: dict[str, Any] | None = None,
):
    return create_app(
        {
            **config(engine),
            "members": members or {},
            "notifiers": notifiers or [],
            "mail": mail or {},
        }
    )


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    """The tool's structured answer; a refusal raises ``ToolError``."""
    async with asyncio.timeout(ENDS):
        got = await client.call_tool(tool, arguments, raise_on_error=True)
    return got.structured_content


async def join(client: Client, **arguments: Any) -> dict[str, Any]:
    return dict(await call(client, "join", **arguments))


async def read(client: Client, uri: str) -> Any:
    [first, *_] = await client.read_resource(uri)
    return json.loads(first.text)


def agents_row(rows: list[dict[str, Any]], address: str) -> dict[str, Any]:
    [row] = [r for r in rows if r["name"] == address]
    return row


# --- join (MBR-24) ---


async def test_join_registers_the_session_and_says_who_it_is(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        got = await join(
            client, namespace="cluster", member_id="claude:s-1", name="cluster-30"
        )
    assert got | {"member_key": "k"} == {
        "namespace": "cluster",
        "name": "cluster-30",
        "address": "cluster/cluster-30",
        "member_key": "k",
        "presence": "online",
    }
    assert re.fullmatch(r"mbr_[0-9a-f]{32}", got["member_key"])
    assert "member_token" not in got


async def test_join_is_idempotent_per_member_id(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(
            client, namespace="cluster", member_id="claude:s-1", title="Fix the docs"
        )
        b = await join(
            client, namespace="cluster", member_id="claude:s-1", title="Fix the docs"
        )
    assert (a["member_key"], a["address"]) == (b["member_key"], b["address"])
    assert a["address"] == "cluster/fix-the-docs"


async def test_a_held_name_is_refused_and_a_derived_one_is_suffixed(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        with pytest.raises(ToolError, match=r"^that name is taken$"):
            await join(client, namespace="cluster", member_id="claude:s-2", name="docs")
        other = await join(
            client, namespace="cluster", member_id="claude:s-3", title="Docs"
        )
    assert other["name"].startswith("docs-") and len(other["name"]) == len("docs-") + 4


async def test_a_configured_agents_name_is_refused(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(
            ToolError, match=r"^that name belongs to a configured agent$"
        ):
            await join(
                client, namespace="default", member_id="claude:s-1", name="assistant"
            )


@pytest.mark.parametrize("name", ["join", "leave"])
async def test_a_member_tools_name_is_refused(engine, name: str) -> None:
    """``join`` and ``leave`` are listed beside the agent tools (MCP-4): a member
    named either would be shadowed by them, so neither is a member's name. A name
    derived from a title skips it."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as joined:
            await join(client, namespace="cluster", member_id="claude:s-1", name=name)
        derived = await join(
            client, namespace="cluster", member_id="claude:s-2", title=name.title()
        )
        listed = {t.name for t in await client.list_tools()}
    assert str(joined.value) == "that name belongs to a Hotline tool"
    assert derived["name"].startswith(f"{name}-")
    assert len(derived["name"]) == len(name) + 5
    assert {"join", "leave"} <= listed


@pytest.mark.parametrize("bad", ["s-1", ":s-1", "claude:", "Claude:s-1"])
async def test_a_member_id_without_a_harness_is_refused(engine, bad: str) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as refused:
            await join(client, namespace="cluster", member_id=bad)
    assert str(refused.value) == (
        "member_id is <harness>:<session id>, the harness a lowercase slug"
    )


async def test_a_bad_accepts_is_refused_with_its_fixed_text(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as accepts:
            await join(
                client,
                namespace="cluster",
                member_id="claude:s-1",
                accepts=["cluster/*", "a b"],
            )
    assert str(accepts.value).startswith("accepts: Value error, accepts item 2 ")
    assert "a b" not in str(accepts.value)


async def test_join_and_leave_are_listed_and_the_instructions_name_neither(
    engine,
) -> None:
    async with serving(build(engine), OpenAIMock()) as served:
        for mode in ("directory", "agents"):
            async with served.mcp({"Hotline-Tools": mode}) as client:
                names = {t.name for t in await client.list_tools()}
                text = client.instructions or ""
                [skill] = await client.read_resource(SKILL)
            assert {"join", "leave"} <= names, mode
            assert text, mode
            assert not NAMES_A_MEMBER_TOOL.search(text + skill.text), mode
        async with served.mcp({"Hotline-Tools": "off"}) as client:
            assert await client.list_tools() == []


# --- leave (MBR-25) ---

STATUS = "io.kubed.hotline/status"


async def test_leave_is_offline_now_and_keeps_the_record(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        got = await join(
            client, namespace="cluster", member_id="claude:s-1", name="docs"
        )
        left = await call(client, "leave", member_id="claude:s-1")
        row = agents_row(await read(client, "a2a://agents/_index.json"), "cluster/docs")
        sent = await call(
            client, "send_message", to="cluster/docs", message="hi", wait_seconds=0
        )
    assert left == {**got, "presence": "offline"}
    assert row["_meta"][STATUS] == "offline"
    assert sent["state"] == "submitted"  # mail is still accepted


async def test_leaving_twice_changes_nothing(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        left = await call(client, "leave", member_id="claude:s-1")
        again = await call(client, "leave", member_id="claude:s-1")
        row = agents_row(await read(client, "a2a://agents/_index.json"), "cluster/docs")
    assert again == left
    assert row["_meta"][STATUS] == "offline"


@pytest.mark.parametrize("unknown", ["claude:never", "never", "claude:", "a b:c"])
async def test_leave_of_no_member_is_refused(engine, unknown: str) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as refused:
            await call(client, "leave", member_id=unknown)
    assert str(refused.value) == "no such member"


async def test_a_join_after_leave_revives_the_same_member(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        await call(client, "leave", member_id="claude:s-1")
        b = await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
    assert (b["member_key"], b["presence"]) == (a["member_key"], "online")


async def test_leave_refuses_a_member_a_runner_joined(engine) -> None:
    """A SessionEnd never leaves a runner-joined member: the runner's job owns it
    (MBR-25). ``leave`` refuses it as ``join`` does, and it stays online."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await member_setup.runner_joined(served.app, "cluster", "job", "claude:r-1")
        with pytest.raises(ToolError) as refused:
            await call(client, "leave", member_id="claude:r-1")
        stays = await present(served.app, "cluster/job")
    assert str(refused.value) == BOUND
    assert stays


# --- a tool call proven by member_id, and renewal (MBR-26) ---


async def froms(app: Any, address: str) -> list[str]:
    """Who each open message in the inbox of ``address`` is from, oldest first."""
    found = await (await app.resolve(TaskRecords)).inbox_mail(DEFAULT_TENANT, address)
    return [MessageView.of(record).from_ for record in found]


@pytest.mark.parametrize("path", ["A", "B"])
async def test_a_send_with_member_id_goes_out_as_the_member(engine, path: str) -> None:
    """Path A's worker carries the member the live request proved."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with served.mcp() as client:
            await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
            ops = await join(
                client, namespace="cluster", member_id="claude:s-2", name="ops"
            )
        sent = {
            "to": "cluster/ops",
            "message": "hi",
            "wait_seconds": 0,
            "member_id": "claude:s-1",
        }
        if path == "A":
            async with served.mcp() as client:
                task = await call_tool_task(client, "send_message", sent)
                async with asyncio.timeout(ENDS):
                    done = (await task.result()).structured_content
        else:
            async with served.mcp(OFF) as client:
                done = await call(client, "send_message", **sent)
        got = await froms(app, ops["address"])
    assert done["state"] == "submitted"
    assert got == ["cluster/docs"]


async def test_a_send_without_member_id_is_the_connection_caller(engine) -> None:
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        ops = await join(
            client, namespace="cluster", member_id="claude:s-2", name="ops"
        )
        await call(
            client, "send_message", to="cluster/ops", message="hi", wait_seconds=0
        )
        got = await froms(app, ops["address"])
    assert got == [CALLER]


@pytest.mark.parametrize(
    ("member_id", "text"),
    [
        ("claude:never", "no such member"),
        ("never", "no such member"),
        ("a b:c", "no such member"),
        (7, "no such member"),
        # Present but null is a bad proof, never no proof: a plugin bug that sends
        # null must not send as the connection's caller.
        (None, "no such member"),
        ("claude:s-1", "the member has left"),
    ],
)
async def test_an_unknown_or_left_member_id_is_refused(
    engine, member_id: Any, text: str
) -> None:
    """Refused as a bad proof (MBR-26), before ``send_message`` runs: no
    fallback to the connection's caller, and nothing is sent."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        ops = await join(
            client, namespace="cluster", member_id="claude:s-2", name="ops"
        )
        await call(client, "leave", member_id="claude:s-1")
        with pytest.raises(ToolError) as refused:
            await call(
                client,
                "send_message",
                to="cluster/ops",
                message="x",
                wait_seconds=0,
                member_id=member_id,
            )
        got = await froms(app, ops["address"])
    assert str(refused.value) == text
    assert got == []


async def test_a_runner_joined_member_is_never_proven_by_member_id(engine) -> None:
    """Its ``member_id`` is no credential: only the runner's token proves it, as a
    ``join`` by that ``member_id`` is refused (MBR-1, MBR-26)."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await member_setup.runner_joined(served.app, "cluster", "job", "claude:r-1")
        ops = await join(
            client, namespace="cluster", member_id="claude:s-2", name="ops"
        )
        with pytest.raises(ToolError) as refused:
            await call(
                client,
                "send_message",
                to="cluster/ops",
                message="x",
                wait_seconds=0,
                member_id="claude:r-1",
            )
        got = await froms(app, ops["address"])
    assert str(refused.value) == BOUND
    assert got == []


async def test_headers_win_over_a_member_id_argument(engine) -> None:
    """Review Focus 4: the headers decide, and the argument never reaches
    ``send_message``'s validation, even one that names no member."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served:
        async with served.mcp() as client:
            await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
            ops = await join(
                client, namespace="cluster", member_id="claude:s-2", name="ops"
            )
        me = await (await app.resolve(Members)).register(
            DEFAULT_TENANT,
            Registration(
                member_id="claude:h-1",
                harness="claude",
                namespace="cluster",
                alias="hdr",
            ),
        )
        proof = member_setup.member_headers(me.model_dump())
        async with served.mcp(proof) as client:
            for member_id in ("claude:s-1", "claude:never", 7):
                await call(
                    client,
                    "send_message",
                    to="cluster/ops",
                    message="x",
                    wait_seconds=0,
                    member_id=member_id,
                )
        got = await froms(app, ops["address"])
    assert got == ["cluster/hdr"] * 3


async def present(app: Any, address: str) -> bool:
    """Whether the member at ``address`` has a live presence."""
    namespace, name = address.split("/")
    found = await (await app.resolve(Members)).find(DEFAULT_TENANT, namespace, name)
    return found is not None and found.online


async def test_a_proven_call_revives_a_lapsed_presence(engine) -> None:
    app = build(engine, {"ttl": 1, "join_ttl": 1, "record_ttl": 60})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        async with asyncio.timeout(ENDS):
            while await present(app, "cluster/docs"):
                await asyncio.sleep(0.1)
        await call(
            client,
            "send_message",
            to="cluster/docs",
            message="note to self",
            wait_seconds=0,
            member_id="claude:s-1",
        )
        revived = await present(app, "cluster/docs")
    assert revived


async def aged(app: Any, member_key: str) -> None:
    """The member's presence, as a renewal finds it a minute and more after it was
    written."""
    records = await app.resolve(MemberRecords)
    store = await app.resolve(Store)
    record = await records.get(DEFAULT_TENANT, member_key)
    assert record is not None
    old = {"at": "2026-01-01T00:00:00.000000Z", "token_hash": record.token_hash}
    await store.update(
        presence_key(DEFAULT_TENANT, member_key),
        lambda _: old,
        create=True,
        ttl=300,
    )


async def test_renewal_writes_once_a_minute(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review Focus 5: many proven calls within a minute write the presence once and
    arm one lapse timer, however they interleave."""
    app = build(engine)
    wrote: list[bool] = []
    noted: list[str] = []
    renew, present = MemberRecords.renew_presence, Notifications.present

    async def spy_renew(self: Any, *args: Any, **kwargs: Any) -> bool:
        got = await renew(self, *args, **kwargs)
        wrote.append(got)
        return got

    async def spy_present(self: Any, tenant: str, key: str, ttl: int) -> None:
        noted.append(key)
        await present(self, tenant, key, ttl)

    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        docs = await join(
            client, namespace="cluster", member_id="claude:s-1", name="docs"
        )
        await aged(app, docs["member_key"])
        monkeypatch.setattr(MemberRecords, "renew_presence", spy_renew)
        monkeypatch.setattr(Notifications, "present", spy_present)
        sent = {
            "to": "cluster/docs",
            "message": "x",
            "wait_seconds": 0,
            "member_id": "claude:s-1",
        }
        await asyncio.gather(*(call(client, "send_message", **sent) for _ in range(5)))
        await call(client, "send_message", **sent)
    assert sorted(wrote) == [False] * 5 + [True]
    assert noted == [docs["member_key"]]


async def test_a_fresh_presence_is_not_written_again(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A join's presence is under a minute old: a proven call writes nothing."""
    app = build(engine)
    wrote: list[bool] = []
    renew = MemberRecords.renew_presence

    async def spy(self: Any, *args: Any, **kwargs: Any) -> bool:
        got = await renew(self, *args, **kwargs)
        wrote.append(got)
        return got

    monkeypatch.setattr(MemberRecords, "renew_presence", spy)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        await call(
            client,
            "send_message",
            to="cluster/docs",
            message="x",
            wait_seconds=0,
            member_id="claude:s-1",
        )
    assert wrote == [False]


async def test_a_renewal_that_fails_never_fails_the_call(
    engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fails(self: Any, *args: Any, **kwargs: Any) -> bool:
        raise StoreUnavailable(SECRET_URL)

    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        monkeypatch.setattr(MemberRecords, "renew_presence", fails)
        with caplog.at_level(logging.DEBUG):
            done = await call(
                client,
                "send_message",
                to="cluster/docs",
                message="x",
                wait_seconds=0,
                member_id="claude:s-1",
            )
    renewal = [r for r in caplog.records if r.name == "kubed.hotline.hub.members"]
    assert done["state"] == "submitted"
    assert [(r.levelname, r.getMessage()) for r in renewal] == [
        ("WARNING", "a member's presence wasn't renewed (StoreUnavailable)")
    ]
    assert "user:pass" not in caplog.text


async def test_a_member_id_reaches_no_log(
    engine, caplog: pytest.LogCaptureFixture
) -> None:
    """``member_id`` is the session's credential: it is never logged, whether the
    call is proven or refused."""
    secret = "claude:sess-0f3e9a"
    app = build(engine)
    with caplog.at_level(logging.DEBUG):
        async with serving(app, OpenAIMock()) as served, served.mcp() as client:
            await join(client, namespace="cluster", member_id=secret, name="docs")
            await call(
                client,
                "send_message",
                to="cluster/docs",
                message="x",
                wait_seconds=0,
                member_id=secret,
            )
            await call(client, "leave", member_id=secret)
            with pytest.raises(ToolError):
                await call(
                    client,
                    "send_message",
                    to="cluster/docs",
                    message="x",
                    wait_seconds=0,
                    member_id=secret,
                )
    # The test's client logs what it sends: only the server's lines count.
    served_lines = [
        logging.Formatter().format(r)
        for r in caplog.records
        if not r.name.startswith(CLIENT_LOGGERS) and r.name != ARGUMENTS_LOGGER
    ]
    assert served_lines
    assert HELD_LOGGERS[ARGUMENTS_LOGGER] >= logging.INFO
    assert not [line for line in served_lines if "sess-0f3e9a" in line]


async def test_a_nested_inbox_read_reads_only_the_proven_members_box(engine) -> None:
    """Review Focus 1: two chats behind one connection config. ``read_resource``
    with one's ``member_id`` reads its box and never the other's; with none it reads
    the connection's own name's, and an unknown one is refused."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:a", name="a")
        await join(client, namespace="cluster", member_id="claude:b", name="b")
        for to in ("cluster/a", "cluster/b"):
            await call(
                client, "send_message", to=to, message=f"for {to}", wait_seconds=0
            )

        async def nested(**proof: Any) -> Any:
            arguments = {"uri": "a2a://inbox/next", **proof}
            async with asyncio.timeout(ENDS):
                got = await client.call_tool("read_resource", arguments)
            return json.loads(got.content[0].text)

        a = await nested(member_id="claude:a")
        b = await nested(member_id="claude:b")
        bare = await nested()
        with pytest.raises(ToolError) as unknown:
            await nested(member_id="claude:c")
        with pytest.raises(ToolError) as null:
            await nested(member_id=None)
    assert a["message"]["text"] == "for cluster/a"
    assert b["message"]["text"] == "for cluster/b"
    assert bare == {"message": None, "uri": None, "waiting": 0}
    assert str(unknown.value) == "no such member"
    assert str(null.value) == "no such member"


@pytest.mark.parametrize("name", ["join", "leave"])
@pytest.mark.parametrize(
    "item",
    ["{name}=cluster/x", "{name}=ops/{name}", "{name}", "cluster/{name}"],
)
async def test_no_selection_item_makes_an_agent_tool_of_a_member_tools_name(
    engine, name: str, item: str
) -> None:
    """An alias, or an exact item naming a covered name, of ``join`` or ``leave`` would
    list an agent tool shadowing the membership tool (MCP-4): the selection is refused
    in MCP-23's text for a bad item, with MAIL-15's reason, on every request."""
    app = build(engine, notifiers=covering("cluster"))
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": item.format(name=name)}
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(headers, mode="legacy") as client,
    ):
        with pytest.raises(MCPError) as listing:
            await client.list_tools()
    assert listing.value.error.message == (
        f"Hotline-Agents item 1 '{item.format(name=name)}' {TOOL_NAME}."
    )


# --- a session's address follows its title (MBR-1, MBR-24) ---

TITLE = "io.kubed.hotline/title"


async def names_in(client: Client) -> set[str]:
    return {r["name"] for r in await read(client, "a2a://agents/_index.json")}


async def test_a_suffixed_name_stays_while_its_title_does(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        first = await join(
            client, namespace="cluster", member_id="claude:s-2", title="Docs"
        )
        await call(client, "leave", member_id="claude:s-1")
        again = await join(
            client, namespace="cluster", member_id="claude:s-2", title="Docs"
        )
    assert first["name"].startswith("docs-")
    assert again["address"] == first["address"]


async def test_no_title_or_an_alias_keeps_the_name_it_gives(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:s-1", title="A")
        untitled = await join(client, namespace="cluster", member_id="claude:s-1")
        unusable = await join(
            client, namespace="cluster", member_id="claude:s-1", title="!!!"
        )
        aliased = await join(
            client,
            namespace="cluster",
            member_id="claude:s-1",
            name="x",
            title="Something else",
        )
    assert a["address"] == untitled["address"] == unusable["address"] == "cluster/a"
    assert aliased["address"] == "cluster/x"


async def test_two_renames_at_once_leave_one_name_held(engine) -> None:
    """Two joins of one session at once, with different titles: the name its record
    ends with is held, and the other is free again."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", title="Start")
        await asyncio.gather(
            join(client, namespace="cluster", member_id="claude:s-1", title="Alpha"),
            join(client, namespace="cluster", member_id="claude:s-1", title="Beta"),
        )
        names = ("cluster/alpha", "cluster/beta", "cluster/start")
        [held] = [n for n in names if await present(served.app, n)]
        [free] = {"cluster/alpha", "cluster/beta"} - {held}
        other = await join(
            client,
            namespace="cluster",
            member_id="claude:s-2",
            title=free.removeprefix("cluster/").title(),
        )
    assert other["address"] == free


async def test_a_rename_with_no_free_name_keeps_the_old_one(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every name the new title derives is taken: the session keeps the name it
    already has (MBR-1), as a heartbeat's rename does."""
    monkeypatch.setattr(members_module, "SLICES", 0)  # the slug alone, no suffixes
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:s-1", title="A")
        await join(client, namespace="cluster", member_id="claude:s-2", title="Docs")
        again = await join(
            client, namespace="cluster", member_id="claude:s-1", title="Docs"
        )
    assert (again["member_key"], again["address"]) == (a["member_key"], "cluster/a")


@pytest.mark.parametrize(
    ("namespace", "title"),
    [("default", "Assistant"), ("cluster", "Join"), ("cluster", "Leave")],
)
async def test_a_rename_to_a_reserved_name_takes_the_suffix(
    engine, namespace: str, title: str
) -> None:
    """A configured agent's name, or a Hotline tool's, is never a member's: a rename
    whose title gives one takes the next derived name (MBR-1, MAIL-15)."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace=namespace, member_id="claude:s-1", title="Start")
        got = await join(
            client, namespace=namespace, member_id="claude:s-1", title=title
        )
    slug = title.lower()
    assert got["name"].startswith(f"{slug}-")
    assert len(got["name"]) == len(slug) + 5


async def test_every_agents_row_carries_its_title(engine) -> None:
    agents = [{**AGENTS[0], "title": "The Assistant"}, *AGENTS[1:]]
    app = create_app({**config(engine), "agents": agents, "members": {}})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", title="Docs")
        await join(client, namespace="cluster", member_id="claude:s-2", name="bare")
        rows = await read(client, "a2a://agents/_index.json")
    titles = {r["name"]: r["_meta"][TITLE] for r in rows}
    # A member's name is an inbox, which has no title (MCP-7).
    assert titles["cluster/docs"] == titles["cluster/bare"] == ""
    assert titles["assistant"] == "The Assistant"
    assert titles["worker"] == "worker"  # a configured title defaults to the name
    assert all(TITLE in r["_meta"] for r in rows)
