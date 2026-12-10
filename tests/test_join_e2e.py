"""``join`` and ``leave`` over MCP, end to end (MBR-24, MBR-25, MCP-4, MCP-6): the real
composition, its lifespan and Docket worker. A session joins by its ``member_id``,
gets its member back on every join, and leaves offline with its record kept. Nothing
inside Hotline is faked, and no backend is reached: mail runs no turn. Takes
``engine``."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from kubed.hotline.domain import DEFAULT_TENANT
from kubed.hotline.hub import Mail, MemberRecords
from kubed.hotline.hub.members import BOUND
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving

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
