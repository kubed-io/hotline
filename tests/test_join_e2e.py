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

from kubed.hotline.domain import DEFAULT_TENANT, TOOL_NAME
from kubed.hotline.hub import Mail, MemberRecords
from kubed.hotline.hub import members as members_module
from kubed.hotline.hub.member_records import presence_key
from kubed.hotline.hub.members import BOUND
from kubed.hotline.hub.wakes import Wakes
from kubed.hotline.main import create_app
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
# MCP-36's one-use read address.
ADDRESS = re.compile(r"a2a://inbox/nxt_[0-9a-f]{32}")
GRANT = re.compile(r"nxt_[0-9a-f]{32}")
# The tools as a text names them (`join`, `join(namespace)`) and the argument: the
# plain words stay free for prose ("an input you leave out").
NAMES_A_MEMBER_TOOL = re.compile(r"`(join|leave)\b|\bmember_id\b")


def build(engine: dict[str, Any], members: dict[str, Any] | None = None):
    return create_app({**config(engine), "members": members or {}})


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
    assert got | {"member_key": "k", "next": "n"} == {
        "namespace": "cluster",
        "name": "cluster-30",
        "address": "cluster/cluster-30",
        "member_key": "k",
        "presence": "online",
        "next": "n",
    }
    assert re.fullmatch(r"mbr_[0-9a-f]{32}", got["member_key"])
    assert "member_token" not in got


async def test_join_gives_the_first_read_address(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        got = await join(client, namespace="cluster", member_id="claude:s-1")
    assert ADDRESS.fullmatch(got["next"])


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
        registered = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "alias": name,
            },
        )
        # A runner's join: a name and no member_id (MBR-15).
        runner = await served.http.post(
            "/members/register", json={"namespace": "cluster", "name": name}
        )
        derived = await join(
            client, namespace="cluster", member_id="claude:s-2", title=name.title()
        )
        listed = {t.name for t in await client.list_tools()}
    assert str(joined.value) == "that name belongs to a Hotline tool"
    for refused in (registered, runner):
        assert (refused.status_code, refused.json()["detail"]) == (
            409,
            "that name belongs to a Hotline tool",
        )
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


@pytest.mark.parametrize(
    "value", ["s-1", "claude:s-1", "https://example.com/chats/s-1", "S-1"]
)
async def test_a_label_holding_the_session_id_is_refused(engine, value: str) -> None:
    """Labels are public, and the session id is the session's credential (MBR-24): a
    value that is it, the whole ``member_id``, or holds it in any case is refused."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as refused:
            await join(
                client,
                namespace="cluster",
                member_id="claude:s-1",
                labels={"session": value},
            )
        rows = await read(client, "a2a://agents/_index.json")
        # A session's registration over HTTP is the same registration.
        http = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "labels": {"session": value},
            },
        )
        # Another value, the harness's included, is a label like any other.
        got = await join(
            client,
            namespace="cluster",
            member_id="claude:s-1",
            labels={"by": "claude", "of": "s-2"},
        )
    assert str(refused.value) == "Value error, a label value is never the session id"
    assert "s-1" not in json.dumps(rows)
    assert (http.status_code, http.json()["detail"]) == (
        400,
        "Value error, a label value is never the session id",
    )
    assert got["presence"] == "online"


async def test_a_bad_label_or_accepts_is_refused_with_its_fixed_text(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as label:
            await join(
                client,
                namespace="cluster",
                member_id="claude:s-1",
                labels={"-bad": "x"},
            )
        with pytest.raises(ToolError) as accepts:
            await join(
                client,
                namespace="cluster",
                member_id="claude:s-1",
                accepts=["cluster/*", "a b"],
            )
    assert str(label.value) == (
        "labels: Value error, a label key is 1 to 63 of A-Za-z0-9._/- from a letter "
        "or digit"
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
    assert left == {**got, "presence": "offline", "next": None}
    assert row["_meta"][STATUS] == "offline"
    assert sent["state"] == "submitted"  # mail is still accepted


async def test_leave_acks_what_next_gave_and_wakes_for_the_rest(engine) -> None:
    """#65's ack-on-leave and MAIL-7's wake, through ``leave``: the message ``_next``
    gave is acked, the other stays, and the box's wake is pending."""
    app = build(engine, {"answer_timeout": 30})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        got = await join(
            client, namespace="cluster", member_id="claude:s-1", name="docs"
        )
        # The same session over HTTP, for a token to read with until MCP-36's read
        # address: the same member, its key kept.
        again = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "alias": "docs",
            },
        )
        assert again.status_code == 200, again.text
        token = again.json()["member_token"]
        assert again.json()["member_key"] == got["member_key"]
        for sender, text in (("dev/alice", "one"), ("dev/bob", "two")):
            async with served.mcp({"Hotline-Agent": sender}) as them:
                await call(
                    them,
                    "send_message",
                    to="cluster/docs",
                    message=text,
                    wait_seconds=0,
                )
        proof = {"Hotline-Member-Key": got["member_key"], "Hotline-Member-Token": token}
        async with served.mcp(proof) as member:
            given = await read(member, "a2a://inbox/_next")
        await call(client, "leave", member_id="claude:s-1")
        mail = await app.resolve(Mail)
        records = await app.resolve(MemberRecords)
        rest = await mail.peek(DEFAULT_TENANT, got["member_key"])
        wake = await records.wake(DEFAULT_TENANT, got["member_key"])
    assert given["message"]["text"] == "one"
    assert [m["text"] for m in rest] == ["two"]
    assert wake is not None and wake.state == "pending"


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
        row = agents_row(await read(client, "a2a://agents/_index.json"), "cluster/docs")
    assert (b["member_key"], b["presence"]) == (a["member_key"], "online")
    assert row["_meta"][STATUS] == "online"


async def runner_bound(served: Any, member_id: str) -> dict[str, Any]:
    """A member a runner joined (``POST /members/register`` with a name and no
    ``member_id``), then bound to the session ``member_id`` by a heartbeat (MBR-16):
    the joined answer, its token included."""
    joined = await served.http.post(
        "/members/register", json={"namespace": "cluster", "name": "job"}
    )
    assert joined.status_code == 200, joined.text
    got = joined.json()
    bound = await served.http.post(
        f"/members/{got['member_key']}/heartbeat",
        json={"member_id": member_id},
        headers={"Hotline-Member-Token": got["member_token"]},
    )
    assert bound.status_code == 204, bound.text
    return got


async def test_leave_refuses_a_member_a_runner_joined(engine) -> None:
    """A SessionEnd never leaves a runner-joined member: the runner's job owns it
    (MBR-16, MBR-25). ``leave`` refuses it as ``join`` does, and it stays online."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await runner_bound(served, "claude:r-1")
        with pytest.raises(ToolError) as refused:
            await call(client, "leave", member_id="claude:r-1")
        row = agents_row(await read(client, "a2a://agents/_index.json"), "cluster/job")
    assert str(refused.value) == BOUND
    assert row["_meta"][STATUS] == "online"


# --- a tool call proven by member_id, and renewal (MBR-26) ---


async def froms(app: Any, member_key: str) -> list[str | None]:
    """Who each message in the member's box is from, oldest first."""
    mail = await app.resolve(Mail)
    return [m["from"] for m in await mail.peek(DEFAULT_TENANT, member_key)]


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
        got = await froms(app, ops["member_key"])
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
        got = await froms(app, ops["member_key"])
    assert got == ["anonymous"]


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
    """Refused as a bad header proof is (MCP-34), before ``send_message`` runs: no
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
        got = await froms(app, ops["member_key"])
    assert str(refused.value) == text
    assert got == []


async def test_a_runner_joined_member_is_never_proven_by_member_id(engine) -> None:
    """Its ``member_id`` is no credential: only the runner's token proves it, as a
    ``join`` by that ``member_id`` is refused (MBR-1, MBR-16)."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await runner_bound(served, "claude:r-1")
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
        got = await froms(app, ops["member_key"])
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
        registered = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:h-1",
                "harness": "claude",
                "namespace": "cluster",
                "alias": "hdr",
            },
        )
        me = registered.json()
        proof = {
            "Hotline-Member-Key": me["member_key"],
            "Hotline-Member-Token": me["member_token"],
        }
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
        got = await froms(app, ops["member_key"])
    assert got == ["cluster/hdr"] * 3


async def status_of(client: Client, address: str) -> str:
    row = agents_row(await read(client, "a2a://agents/_index.json"), address)
    return row["_meta"][STATUS]


async def test_a_proven_call_revives_a_lapsed_presence(engine) -> None:
    app = build(engine, {"ttl": 1, "join_ttl": 1, "record_ttl": 60})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", name="docs")
        async with asyncio.timeout(ENDS):
            while await status_of(client, "cluster/docs") != "offline":
                await asyncio.sleep(0.1)
        await call(
            client,
            "send_message",
            to="cluster/docs",
            message="note to self",
            wait_seconds=0,
            member_id="claude:s-1",
        )
        revived = await status_of(client, "cluster/docs")
    assert revived == "online"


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
    renew, present = MemberRecords.renew_presence, Wakes.present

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
        monkeypatch.setattr(Wakes, "present", spy_present)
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
    with one's ``member_id`` reads its box and never the other's; with none, or an
    unknown one, there is no box at all."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:a", name="a")
        await join(client, namespace="cluster", member_id="claude:b", name="b")
        for to in ("cluster/a", "cluster/b"):
            await call(
                client, "send_message", to=to, message=f"for {to}", wait_seconds=0
            )

        async def nested(**proof: Any) -> Any:
            arguments = {"uri": "a2a://inbox/_next", **proof}
            async with asyncio.timeout(ENDS):
                got = await client.call_tool("read_resource", arguments)
            return json.loads(got.content[0].text)

        a = await nested(member_id="claude:a")
        b = await nested(member_id="claude:b")
        with pytest.raises(ToolError) as bare:
            await nested()
        with pytest.raises(ToolError) as unknown:
            await nested(member_id="claude:c")
        with pytest.raises(ToolError) as null:
            await nested(member_id=None)
    assert a["message"]["text"] == "for cluster/a"
    assert b["message"]["text"] == "for cluster/b"
    assert str(bare.value) == "Resource not found: 'a2a://inbox/_next'"
    assert str(unknown.value) == "no such member"
    assert str(null.value) == "no such member"


# --- the one-use read address (MCP-36) ---


def plain(uri: str) -> str:
    return f"Resource not found: '{uri}'"


async def mail_to(client: Client, to: str, *texts: str) -> None:
    for text in texts:
        await call(client, "send_message", to=to, message=text, wait_seconds=0)


async def missed(client: Client, uri: str) -> str:
    """The text a read of ``uri`` misses with."""
    with pytest.raises(MCPError) as raised:
        await client.read_resource(uri)
    return raised.value.error.message


async def test_the_chain_reads_the_chats_own_mail(engine) -> None:
    """Review Focus 1: two chats behind one connection config each read only their
    own box by following ``next``, and a null message still gives the next."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:a", name="a")
        b = await join(client, namespace="cluster", member_id="claude:b", name="b")
        await mail_to(client, "cluster/a", "for a")
        await mail_to(client, "cluster/b", "for b")
        first = await read(client, a["next"])
        then = await read(client, first["next"])
        theirs = await read(client, b["next"])
    assert first["message"]["text"] == "for a"
    assert (first["uri"], first["remaining"]) == (
        f"a2a://inbox/{first['message']['id']}",
        0,
    )
    assert first["inbox"] == "a2a://inbox/_index.md"
    assert ADDRESS.fullmatch(first["next"]) and first["next"] != a["next"]
    assert then["message"] is None and ADDRESS.fullmatch(then["next"])
    assert theirs["message"]["text"] == "for b"


async def test_the_chain_carries_the_prefix(engine) -> None:
    """Behind a gateway, ``next`` is written in the request's prefix as ``uri`` is
    (GW-11), and the prefixed address reads."""
    prefixed = {"Hotline-Resource-Prefix": "hl+"}
    async with (
        serving(build(engine), OpenAIMock()) as served,
        served.mcp(prefixed) as client,
    ):
        got = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "hi")
        first = await read(client, got["next"])
    assert got["next"].startswith("hl+a2a://inbox/nxt_")
    assert ADDRESS.fullmatch(got["next"].removeprefix("hl+"))
    assert first["message"]["text"] == "hi"
    assert first["uri"].startswith("hl+a2a://inbox/")
    assert ADDRESS.fullmatch(first["next"].removeprefix("hl+"))


async def test_a_read_address_is_spent_by_its_read(engine) -> None:
    """Review Focus 2: a retry of a read address (or a copy from a trace) is the
    plain miss, and the next good read acknowledges what the first gave."""
    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "one", "two")
        once = await read(client, a["next"])
        again = await missed(client, a["next"])
        then = await read(client, once["next"])
        left = [
            m["text"]
            for m in await (await app.resolve(Mail)).peek(
                DEFAULT_TENANT, a["member_key"]
            )
        ]
    assert once["message"]["text"] == "one"
    assert again == plain(a["next"])
    assert then["message"]["text"] == "two"
    assert left == ["two"]


async def test_two_reads_of_one_address_at_once_one_wins(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "one", "two")
        async with asyncio.timeout(ENDS):
            got = await asyncio.gather(
                client.read_resource(a["next"]),
                client.read_resource(a["next"]),
                return_exceptions=True,
            )
    won = [json.loads(g[0].text) for g in got if not isinstance(g, BaseException)]
    lost = [g for g in got if isinstance(g, BaseException)]
    assert len(won) == 1 and won[0]["message"]["text"] == "one"
    assert [type(e) for e in lost] == [MCPError]
    assert lost[0].error.message == plain(a["next"])


async def test_a_join_ends_the_older_addresses(engine) -> None:
    """Review Focus 3: a join while an older address is unread."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        old = await join(client, namespace="cluster", member_id="claude:a", name="a")
        new = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "hi")
        stale = await missed(client, old["next"])
        got = await read(client, new["next"])
    assert stale == plain(old["next"])
    assert got["message"]["text"] == "hi"


async def test_no_proof_is_never_another_chats_inbox(engine) -> None:
    """No proof, a malformed, unknown, spent, left member's or another tenant's
    address: each is the plain miss, and none takes the chat's mail."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "for a")
        gone = await join(client, namespace="cluster", member_id="claude:c", name="c")
        await mail_to(client, "cluster/c", "for c")
        await call(client, "leave", member_id="claude:c")
        async with served.mcp({"Hotline-Tenant": "other"}) as elsewhere:
            theirs = await join(
                elsewhere, namespace="cluster", member_id="claude:a", name="a"
            )
            await mail_to(elsewhere, "cluster/a", "other tenant")
        spent = await read(
            client,
            (await join(client, namespace="cluster", member_id="claude:d", name="d"))[
                "next"
            ],
        )
        uris = [
            "a2a://inbox/_next",
            "a2a://inbox/nxt_" + "0" * 32,
            "a2a://inbox/nxt_bogus",
            a["next"].upper().replace("A2A://INBOX/", "a2a://inbox/"),
            gone["next"],
            theirs["next"],
        ]
        misses = {uri: await missed(client, uri) for uri in uris}
        # The chat's own address still reads its mail: no miss took it.
        own = await read(client, a["next"])
    assert spent["message"] is None
    assert misses == {uri: plain(uri) for uri in uris}
    assert own["message"]["text"] == "for a"


async def test_a_grant_is_stored_only_as_its_hash(
    engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The store holds ``t:<tenant>:grant:<sha256>`` → ``{member_key, token_hash}``,
    for ``join_ttl``, and no key or value holds the grant itself. A client joins again
    long before that, so an unread grant is gone in an hour, not a week."""
    import hashlib

    from kubed.hotline.hub.member_records import grant_key

    ttls: dict[str, Any] = {}
    update = Store.update

    async def spy(self: Store, key: str, *args: Any, **kwargs: Any) -> Any:
        if ":grant:" in key:
            ttls[key] = kwargs.get("ttl")
        return await update(self, key, *args, **kwargs)

    monkeypatch.setattr(Store, "update", spy)
    app = build(engine, {"record_ttl": 7777, "join_ttl": 3333})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        got = await join(client, namespace="cluster", member_id="claude:a", name="a")
        store = await app.resolve(Store)
        records = await app.resolve(MemberRecords)
        record = await records.get(DEFAULT_TENANT, got["member_key"])
        grant = got["next"].removeprefix("a2a://inbox/")
        key = grant_key(DEFAULT_TENANT, grant)
        held = await store.get(key)
        keys = [k async for k in store.keys("")]
        values = await store.get_many(keys)
    digest = hashlib.sha256(grant.encode()).hexdigest()
    assert key == f"t:{DEFAULT_TENANT}:grant:{digest}"
    assert record is not None
    assert held == {"member_key": got["member_key"], "token_hash": record.token_hash}
    assert ttls == {key: 3333}
    assert grant not in json.dumps([keys, values])


async def test_a_read_renews_the_presence(engine) -> None:
    # A session's presence lives ttl; its read address lives join_ttl, past the lapse.
    app = build(engine, {"ttl": 1, "join_ttl": 30, "record_ttl": 60})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        got = await join(client, namespace="cluster", member_id="claude:a", name="a")
        async with asyncio.timeout(ENDS):
            while await status_of(client, "cluster/a") != "offline":
                await asyncio.sleep(0.1)
        await read(client, got["next"])
        revived = await status_of(client, "cluster/a")
    assert revived == "online"


async def test_every_logger_that_quotes_a_read_masks_its_grant(
    engine, caplog: pytest.LogCaptureFixture
) -> None:
    """The masked loggers are the ones that write: kubed-mcp's library reads log on
    its module's logger, and Hotline's ``answered`` on its own. A grant written to
    either in a served app reaches no handler."""
    from kubed.mcp import _libraries

    from kubed.hotline.mcp import library

    grant = "nxt_" + "ab" * 16
    names = (_libraries.log.name, library.log.name)
    async with serving(build(engine), OpenAIMock()):
        with caplog.at_level(logging.DEBUG):
            for name in names:
                logging.getLogger(name).warning(
                    "a read of a2a://inbox/%s failed", grant
                )
    lines = [r.getMessage() for r in caplog.records if r.name in names]
    assert lines == ["a read of a2a://inbox/nxt_*** failed"] * 2


async def test_a_live_grant_reaches_no_log(
    engine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A read whose store fails before it takes the grant leaves the grant live:
    FastMCP's ``Error reading resource '<uri>'`` and its DEBUG lines are masked, so
    no server log line holds it. The grant still reads afterwards."""
    take = MemberRecords.take_grant

    async def fails(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise StoreUnavailable(SECRET_URL)

    app = build(engine)
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        got = await join(client, namespace="cluster", member_id="claude:a", name="a")
        await mail_to(client, "cluster/a", "hi")
        grant = GRANT.search(got["next"]).group()
        monkeypatch.setattr(MemberRecords, "take_grant", fails)
        with caplog.at_level(logging.DEBUG):
            for name in (ARGUMENTS_LOGGER, "fastmcp", "kubed", "mcp"):
                logging.getLogger(name).setLevel(logging.DEBUG)
            try:
                down = await missed(client, got["next"])
            finally:
                for name in (ARGUMENTS_LOGGER, "fastmcp", "kubed", "mcp"):
                    logging.getLogger(name).setLevel(logging.NOTSET)
        monkeypatch.setattr(MemberRecords, "take_grant", take)
        after = await read(client, got["next"])
    served_lines = [
        logging.Formatter().format(r)
        for r in caplog.records
        if not r.name.startswith(CLIENT_LOGGERS)
    ]
    assert down == f"{plain(got['next'])}: Hotline's store can't be reached; try again."
    assert served_lines
    assert not [line for line in served_lines if grant in line]
    # The miss was logged, its address masked.
    assert [line for line in served_lines if "inbox/nxt_***" in line]
    assert "user:pass" not in caplog.text
    assert after["message"]["text"] == "hi"


@pytest.mark.parametrize("name", ["join", "leave"])
@pytest.mark.parametrize(
    "item",
    ["{name}=cluster/x", "{name}=ops/{name}", "{name}", "cluster/{name}"],
)
async def test_no_selection_item_makes_an_agent_tool_of_a_member_tools_name(
    engine, name: str, item: str
) -> None:
    """An alias, or an exact item naming an open box, of ``join`` or ``leave`` would
    list an agent tool shadowing the membership tool (MCP-4): the selection is refused
    in MCP-23's text for a bad item, with MAIL-15's reason, on every request."""
    app = build(engine, {"namespaces": [{"name": "cluster", "mailbox": "open"}]})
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


async def test_a_retitled_session_is_renamed_and_keeps_its_mail(engine) -> None:
    """A rename works as if the session had that name the whole time: mail sent to
    the old name before it is the new name's, and the old name is gone."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        a = await join(
            client, namespace="cluster", member_id="claude:s-1", title="Fix the docs"
        )
        await mail_to(client, "cluster/fix-the-docs", "before")
        b = await join(
            client, namespace="cluster", member_id="claude:s-1", title="Ship the docs"
        )
        got = await read(client, b["next"])
        listed = await names_in(client)
        free = await join(
            client, namespace="cluster", member_id="claude:s-2", title="Fix the docs"
        )
    assert a["address"] == "cluster/fix-the-docs"
    assert (b["member_key"], b["address"]) == (a["member_key"], "cluster/ship-the-docs")
    assert got["message"]["text"] == "before"
    assert "cluster/ship-the-docs" in listed
    assert "cluster/fix-the-docs" not in listed
    assert free["address"] == "cluster/fix-the-docs"  # released, no redirect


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


async def test_a_heartbeats_title_renames_a_registered_session(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        reg = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "title": "Old work",
            },
        )
        got = reg.json()
        await mail_to(client, "cluster/old-work", "before")
        beat = await served.http.post(
            f"/members/{got['member_key']}/heartbeat",
            json={"title": "New work"},
            headers={"Hotline-Member-Token": got["member_token"]},
        )
        listed = await names_in(client)
        taken = await served.http.post(
            f"/members/{got['member_key']}/inbox/take",
            json={},
            headers={"Hotline-Member-Token": got["member_token"]},
        )
    assert beat.status_code == 204
    assert "cluster/new-work" in listed and "cluster/old-work" not in listed
    assert [m["text"] for m in taken.json()["messages"]] == ["before"]


async def test_two_renames_at_once_leave_one_name_held(engine) -> None:
    """Two joins of one session at once, with different titles: the name its record
    ends with is held, and the other is free again."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", title="Start")
        await asyncio.gather(
            join(client, namespace="cluster", member_id="claude:s-1", title="Alpha"),
            join(client, namespace="cluster", member_id="claude:s-1", title="Beta"),
        )
        listed = await names_in(client)
        [held] = {"cluster/alpha", "cluster/beta"} & listed
        [free] = {"cluster/alpha", "cluster/beta"} - {held}
        other = await join(
            client,
            namespace="cluster",
            member_id="claude:s-2",
            title=free.removeprefix("cluster/").title(),
        )
    assert "cluster/start" not in listed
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


async def test_a_heartbeats_title_never_renames_an_alias(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        reg = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "alias": "mine",
                "title": "Old work",
            },
        )
        got = reg.json()
        beat = await served.http.post(
            f"/members/{got['member_key']}/heartbeat",
            json={"title": "New work"},
            headers={"Hotline-Member-Token": got["member_token"]},
        )
        listed = await names_in(client)
    assert beat.status_code == 204
    assert "cluster/mine" in listed and "cluster/new-work" not in listed


async def test_a_runner_joined_member_keeps_its_name_whatever_its_title(
    engine,
) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        got = await runner_bound(served, "claude:s-1")
        beat = await served.http.post(
            f"/members/{got['member_key']}/heartbeat",
            json={"title": "Another title"},
            headers={"Hotline-Member-Token": got["member_token"]},
        )
        listed = await names_in(client)
    assert beat.status_code == 204
    assert "cluster/job" in listed and "cluster/another-title" not in listed


async def test_every_agents_row_carries_its_title(engine) -> None:
    agents = [{**AGENTS[0], "title": "The Assistant"}, *AGENTS[1:]]
    app = create_app({**config(engine), "agents": agents, "members": {}})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await join(client, namespace="cluster", member_id="claude:s-1", title="Docs")
        await join(client, namespace="cluster", member_id="claude:s-2", name="bare")
        rows = await read(client, "a2a://agents/_index.json")
    titles = {r["name"]: r["_meta"][TITLE] for r in rows}
    assert titles["cluster/docs"] == "Docs"
    assert titles["cluster/bare"] == ""
    assert titles["assistant"] == "The Assistant"
    assert titles["worker"] == "worker"  # a configured title defaults to the name
    assert all(TITLE in r["_meta"] for r in rows)
