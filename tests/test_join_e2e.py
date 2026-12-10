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
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Mail, MemberRecords
from kubed.hotline.hub.member_records import presence_key
from kubed.hotline.hub.members import BOUND
from kubed.hotline.hub.wakes import Wakes
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving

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


@pytest.mark.xfail(strict=True, reason="MCP-36's read address is #102's Task 6")
async def test_join_gives_the_first_read_address(engine) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        got = await join(client, namespace="cluster", member_id="claude:s-1")
    assert re.fullmatch(r"a2a://inbox/_next/nxt_[0-9a-f]{32}", got["next"])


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


@pytest.mark.parametrize("bad", ["s-1", ":s-1", "claude:", "Claude:s-1"])
async def test_a_member_id_without_a_harness_is_refused(engine, bad: str) -> None:
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as refused:
            await join(client, namespace="cluster", member_id=bad)
    assert str(refused.value) == (
        "member_id is <harness>:<session id>, the harness a lowercase slug"
    )


async def test_a_label_holding_the_session_id_is_refused(engine) -> None:
    """Labels are public, and the session id is the session's credential (MBR-24)."""
    async with serving(build(engine), OpenAIMock()) as served, served.mcp() as client:
        with pytest.raises(ToolError) as refused:
            await join(
                client,
                namespace="cluster",
                member_id="claude:s-1",
                labels={"session": "s-1"},
            )
        rows = await read(client, "a2a://agents/_index.json")
        # A session's registration over HTTP is the same registration.
        http = await served.http.post(
            "/members/register",
            json={
                "member_id": "claude:s-1",
                "harness": "claude",
                "namespace": "cluster",
                "labels": {"session": "s-1"},
            },
        )
        # Another value, the harness's included, is a label like any other.
        got = await join(
            client,
            namespace="cluster",
            member_id="claude:s-1",
            labels={"by": "claude", "of": "s-10"},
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
            assert not re.search(r"\b(join|leave|member_id)\b", text + skill.text), mode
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
    assert a["message"]["text"] == "for cluster/a"
    assert b["message"]["text"] == "for cluster/b"
    assert str(bare.value) == "Resource not found: 'a2a://inbox/_next'"
    assert str(unknown.value) == "no such member"
