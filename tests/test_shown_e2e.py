"""End to end, what Hotline shows for an inbox (MAIL-24, MCP-7, MCP-39, MCP-40,
HTTP-2, MAIL-37): the plain name while the name has one inbox, the full address once
it has more, and the plain name again once the second is forgotten. The real
composition, its lifespan and Docket worker, and the webhook notifier reaching the
mock's ``/notify``. Nothing inside Hotline is faked."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

import pytest
from kubed.mcp import ToolError
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import TaskRecords
from kubed.hotline.hub.records import inbox_record_key, names_key
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving, stored

pytestmark = pytest.mark.unit

ALICE = {"Hotline-Agent": "alice"}
# A sixteen-digit run of hex: a subject's hash (STA-1), which no address shows.
DIGEST = re.compile(r"[0-9a-f]{16}")


# The notifier: a webhook, answered by the mock's ``POST /notify``.
WEBHOOK = {
    "kind": "webhook",
    "addresses": "web/*",
    "url": "https://hooks.example.com/notify",
}


def docs(client: str, **headers: str) -> dict[str, str]:
    return {"Hotline-Agent": "docs", "Hotline-Client": client, **headers}


async def read(client: Any, uri: str) -> Any:
    return json.loads((await client.read_resource(uri))[0].text)


async def send(client: Any, **sent: Any) -> dict[str, Any]:
    out = await client.call_tool("send_message", {"wait_seconds": 0, **sent})
    return out.structured_content


@pytest.fixture
def app(engine):
    return create_app({**config(engine), "notifiers": [WEBHOOK]})


async def test_a_second_inbox_changes_every_shown_address_and_back(app) -> None:
    store = await app.resolve(Store)
    outcomes: list[str] = []

    async def seen(stage: int, me: Any, alice: Any, picky: Any | None) -> list[Any]:
        """What ``docs@claude``'s inbox is shown as at ``stage``, everywhere: alice
        reads the outcomes of all it asked, bob the message docs sent it, which it
        answers at its ``from`` (MAIL-33)."""
        # A read keeps docs live, so a refusal lists it among the online agents.
        await read(me, "a2a://inbox/_index.json")
        mailed = (await send(me, to="bob", message="hi"))["task_id"]
        sender = (await read(bob, f"a2a://inbox/{mailed}"))["from"]
        await send(bob, to=sender, task_id=mailed, message="got it")
        answered = await stored(app, mailed, "default/docs@.claude")
        assert answered.state == TaskState.COMPLETED
        asked = await send(alice, to="docs@claude", message="q")
        await send(me, to="alice", task_id=asked["task_id"], message="a")
        outcomes.append(asked["task_id"])

        async def outcome_posted() -> bool:
            return (
                await stored(app, asked["task_id"], "default/alice@.other")
            ).state == (TaskState.COMPLETED)

        await until(outcome_posted, timeout=ENDS)
        await send(me, to=f"web/s{stage}", message="hi")
        await until(lambda: len(notified()) == stage, timeout=ENDS)
        note = notified()[-1]

        rows = await read(alice, "a2a://agents/_index.json")
        listed = await app_agents()
        unknown = None
        if picky is not None:
            with pytest.raises(ToolError) as refused:
                await send(picky, to="nobody", message="hi")
            unknown = str(refused.value)
        return [
            sorted(r["name"] for r in rows if r["name"].startswith("docs")),
            sorted(a["name"] for a in listed if a["name"].startswith("docs")),
            [(await read(me, "a2a://agents/_me"))[k] for k in ("name", "address")],
            sender,
            {(await read(alice, f"a2a://inbox/{i}"))["from"] for i in outcomes},
            (note["address"], note["from"]["name"]),
            unknown,
        ]

    async def app_agents() -> list[dict[str, Any]]:
        got = await served.http.get("/agents", params={"status": "all"})
        assert got.status_code == 200
        return got.json()["agents"]

    def notified() -> list[Any]:
        return [s.json for s in mock.requests if s.path == "/notify"]

    mock = OpenAIMock()
    async with serving(app, mock) as served, asyncio.timeout(ENDS):
        selection = {**ALICE, "Hotline-Agents": "assistant, docs"}
        async with (
            served.mcp(docs("claude"), mode="legacy") as me,
            served.mcp(ALICE, mode="legacy") as alice,
            served.mcp({"Hotline-Agent": "bob"}, mode="legacy") as bob,
            served.mcp(selection, mode="legacy") as picky,
        ):
            one = await seen(1, me, alice, picky)
            async with served.mcp(docs("antigravity"), mode="legacy") as other:
                await other.read_resource("a2a://agents/_me")
                two = await seen(2, me, alice, None)
            await store.delete(
                inbox_record_key(DEFAULT_TENANT, "default/docs@.antigravity")
            )
            three = await seen(3, me, alice, picky)

    alone = "Unknown agent 'nobody'. Available agents in this session's " + (
        "Hotline-Agents selection: assistant, docs. Read a2a://agents/_index.md to "
        "inspect."
    )
    # The index, GET /agents, _me's name and address, a message's from, every
    # outcome's from, a notification's address and from.name, and a refusal.
    assert one == [
        ["docs"],
        ["docs"],
        ["docs", "docs"],
        "docs",
        {"docs"},
        ("web/s1", "docs"),
        alone,
    ]
    assert two == [
        ["docs@antigravity", "docs@claude"],
        ["docs@antigravity", "docs@claude"],
        ["docs", "docs@claude"],
        "docs@claude",
        {"docs@claude"},
        ("web/s2", "docs@claude"),
        None,
    ]
    assert three == [
        ["docs"],
        ["docs"],
        ["docs", "docs"],
        "docs",
        {"docs"},
        ("web/s3", "docs"),
        alone,
    ]

    shown = json.dumps([one, two, three], default=list)
    assert DIGEST.search(shown) is None


async def test_mail_waiting_in_the_first_inbox_survives_the_second(app) -> None:
    """MAIL-24: nothing is moved, lost or given twice when a name gains an inbox."""
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude"), mode="legacy") as me,
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        asked = await send(alice, to="docs", message="q")
        async with served.mcp(docs("antigravity"), mode="legacy") as other:
            theirs = await read(other, "a2a://inbox/next")
            taken = await read(me, "a2a://inbox/next")
            await send(me, to="alice", task_id=asked["task_id"], message="a")
            again = await read(me, "a2a://inbox/next")
        record = await stored(app, asked["task_id"], "default/alice@.other")
    assert theirs == {"message": None, "uri": None, "waiting": 0}
    assert taken["message"]["task_id"] == asked["task_id"]
    assert taken["message"]["from"] == "alice"
    assert again == {"message": None, "uri": None, "waiting": 0}
    assert (record.state, record.messages[-1].parts[0].text) == (
        TaskState.COMPLETED,
        "a",
    )


async def test_a_view_after_a_write_shows_the_plain_name_when_its_read_fails(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path B send's task is written before its view is shown: a store that fails
    the shown read still returns the task, under its plain name (MAIL-24, MAIL-34).
    ``docs`` has two inboxes, so a read that worked would show ``docs@claude``."""
    store, records = await app.resolve(Store), await app.resolve(TaskRecords)
    names = names_key(DEFAULT_TENANT, "default/docs")
    async with (
        serving(app, OpenAIMock()) as served,
        asyncio.timeout(ENDS),
        served.mcp(docs("claude"), mode="legacy") as me,
        served.mcp(docs("antigravity"), mode="legacy"),
        served.mcp(ALICE, mode="legacy") as alice,
    ):
        asking = asyncio.create_task(
            send(alice, to="docs@claude", message="q", wait_seconds=ENDS)
        )

        async def waiting() -> list[Any]:
            return await records.inbox_mail(DEFAULT_TENANT, "default/docs@.claude")

        await until(waiting, timeout=ENDS)
        [mail] = await waiting()
        real = store.get

        async def get(key: str, *args: Any, **kwargs: Any) -> Any:
            if key == names:
                raise StoreUnavailable(
                    "the store at store.example.com can't be reached"
                )
            return await real(key, *args, **kwargs)

        monkeypatch.setattr(store, "get", get)
        answer = await send(me, to="alice", task_id=mail.task_id, message="a")
        asked = await asking
    assert (asked["task_id"], asked["agent"], asked["state"]) == (
        mail.task_id,
        "docs",
        "completed",
    )
    assert (answer["agent"], answer["state"]) == ("docs", "completed")
