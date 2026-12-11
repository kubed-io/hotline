"""A member's task reaches its inbox as mail once it settles after its send returned
(MAIL-22), end to end: the real composition, its lifespan and Docket worker, with the
``openai_responses`` backend reaching ``OpenAIMock``. Every step goes through a door a
real client uses: members join and send over MCP as the ``hotline`` plugin does
(``join`` and ``send_message`` with a ``member_id``), and read their inbox through the
one-use read address. A send to a member is an MCP task (path A); a send to an agent is
a plain call (path B), as the plugin's is. Takes ``engine``."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client
from starlette.requests import Request
from starlette.responses import Response

from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, Served, config, serving

pytestmark = pytest.mark.unit

IN_WORK = {"Hotline-Tenant": "work"}
ALICE = "claude:alice"
BOB = "claude:bob"


async def call(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    """The tool's structured answer; a refusal raises ``ToolError``."""
    got = await client.call_tool(tool, arguments, raise_on_error=True)
    return dict(got.structured_content)


async def read(client: Client, uri: str) -> dict[str, Any]:
    [first, *_] = await client.read_resource(uri)
    return json.loads(first.text)


class Held(OpenAIMock):
    """``OpenAIMock`` holding every request until ``gate`` is set: a send that waits
    no time returns before its turn settles."""

    async def _responses(self, request: Request) -> Response:
        await self.gate.wait()
        return await super()._responses(request)


class Inbox:
    """A member's inbox as the plugin reads it: each read spends its address and
    answers the next one."""

    def __init__(self, client: Client, grant: str) -> None:
        self._client = client
        self._grant = grant

    async def read(self) -> dict[str, Any] | None:
        """The next message, or None when the inbox is empty."""
        got = await read(self._client, self._grant)
        self._grant = got["next"]
        return got["message"]

    async def arrives(self) -> dict[str, Any]:
        """The next message, read again until one is there."""
        async with asyncio.timeout(ENDS):
            while True:
                message = await self.read()
                if message is not None:
                    return message
                await asyncio.sleep(0.02)


async def join(client: Client, member_id: str, name: str) -> Inbox:
    joined = await call(
        client, "join", namespace="cluster", member_id=member_id, name=name
    )
    return Inbox(client, joined["next"])


def app_for(engine: dict[str, Any]) -> Any:
    return create_app(
        {**config(engine), "members": {"namespaces": [{"name": "cluster"}]}}
    )


async def settled(served: Served, task_id: str) -> dict[str, Any]:
    """Alice's task once it settles, read by her address alone (no proof)."""
    async with served.mcp({**IN_WORK, "Hotline-Agent": "cluster/alice"}) as reader:
        async with asyncio.timeout(ENDS):
            while True:
                task = await read(reader, f"a2a://tasks/{task_id}?wait=5")
                if task["state"] not in ("submitted", "working"):
                    return task


async def test_a_members_answer_reaches_the_senders_inbox(engine) -> None:
    async with (
        serving(app_for(engine), OpenAIMock()) as served,
        served.mcp(IN_WORK) as client,
    ):
        alice = await join(client, ALICE, "alice")
        bob = await join(client, BOB, "bob")
        sent = await call(
            client,
            "send_message",
            to="cluster/bob",
            message="ping",
            wait_seconds=0,
            member_id=ALICE,
        )
        asked = await bob.read()
        answered = await call(
            client,
            "send_message",
            to="cluster/alice",
            message="pong",
            member_id=BOB,
        )
        mail = await alice.arrives()
        after = (await alice.read(), await bob.read())
    assert sent["state"] == "submitted"
    assert asked is not None and asked["from"] == "cluster/alice"
    assert (answered["task_id"], answered["state"]) == (sent["task_id"], "completed")
    assert mail | {"id": "i"} == {
        "id": "i",
        "from": "cluster/bob",
        "task_id": sent["task_id"],
        "context_id": sent["context_id"],
        "state": "completed",
        "text": "pong",
    }
    # One mail, and none to the member that answered: its send returned the task.
    assert after == (None, None)


async def test_a_backend_reply_after_the_send_returned_is_mailed(engine) -> None:
    mock = OpenAIMock()
    async with (
        serving(app_for(engine), mock) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
    ):
        alice = await join(client, ALICE, "alice")
        sent = await call(
            client,
            "send_message",
            to="assistant",
            message="gated",
            wait_seconds=0,
            member_id=ALICE,
        )
        mock.gate.set()
        mail = await alice.arrives()
        again = await alice.read()
    assert sent["state"] in ("submitted", "working")
    assert mail | {"id": "i"} == {
        "id": "i",
        "from": "assistant",
        "task_id": sent["task_id"],
        "context_id": sent["context_id"],
        "state": "completed",
        "text": "turn 1",
    }
    assert again is None


async def test_a_reply_the_send_returned_is_not_mailed(engine) -> None:
    async with (
        serving(app_for(engine), OpenAIMock()) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
    ):
        alice = await join(client, ALICE, "alice")
        sent = await call(
            client, "send_message", to="assistant", message="hi", member_id=ALICE
        )
        # Decided before the send returned: nothing is on its way.
        mail = await alice.read()
    assert sent["state"] == "completed"
    assert mail is None


async def test_an_input_is_mailed_and_its_answer_returned_inline(engine) -> None:
    mock = Held()
    async with (
        serving(app_for(engine), mock) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
    ):
        alice = await join(client, ALICE, "alice")
        sent = await call(
            client,
            "send_message",
            to="deployer",
            message="deploy",
            wait_seconds=0,
            member_id=ALICE,
        )
        mock.gate.set()
        mail = await alice.arrives()
        [pending] = mail["pending_inputs"]
        done = await call(
            client,
            "send_message",
            to="deployer",
            task_id=sent["task_id"],
            inputs={pending["input_id"]: True},
            member_id=ALICE,
        )
        after = await alice.read()
    assert sent["state"] in ("submitted", "working")
    assert (mail["from"], mail["task_id"], mail["state"]) == (
        "deployer",
        sent["task_id"],
        "input_required",
    )
    assert pending["kind"] == "approval"
    assert f"task_id='{sent['task_id']}'" in mail["text"]
    assert done["state"] == "completed"
    assert after is None


async def test_a_failure_is_mailed_redacted_as_the_task_is(engine) -> None:
    mock = Held()
    async with (
        serving(app_for(engine), mock) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
    ):
        alice = await join(client, ALICE, "alice")
        sent = await call(
            client,
            "send_message",
            to="assistant",
            message="leak",
            wait_seconds=0,
            member_id=ALICE,
        )
        mock.gate.set()
        task = await settled(served, sent["task_id"])
        mail = await alice.arrives()
    assert sent["state"] in ("submitted", "working")
    assert (mail["state"], task["state"]) == ("failed", "failed")
    assert mail["text"] == task["status_message"]
    assert "sk-test" not in json.dumps(mail)
    assert "pw@" not in json.dumps(mail)


async def test_a_sender_that_is_not_a_member_gets_no_mail(engine) -> None:
    mock = OpenAIMock()
    async with (
        serving(app_for(engine), mock) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
        served.mcp(
            {**IN_WORK, "Hotline-Agent": "cluster/alice"}, mode="legacy"
        ) as named,
    ):
        alice = await join(client, ALICE, "alice")
        # Her address, named by a header: no proof, so not her member.
        sent = await call(
            named, "send_message", to="assistant", message="gated", wait_seconds=0
        )
        mock.gate.set()
        task = await settled(served, sent["task_id"])
        mail = await alice.read()
    assert task["state"] == "completed"
    assert mail is None


async def test_a_task_the_sender_cancels_is_not_mailed(engine) -> None:
    async with (
        serving(app_for(engine), OpenAIMock()) as served,
        served.mcp(IN_WORK, mode="legacy") as client,
    ):
        alice = await join(client, ALICE, "alice")
        sent = await call(
            client,
            "send_message",
            to="assistant",
            message="gated",
            wait_seconds=0,
            member_id=ALICE,
        )
        cancelled = await call(
            client, "cancel_task", task_id=sent["task_id"], member_id=ALICE
        )
        mail = await alice.read()
    assert cancelled["state"] == "cancelled"
    assert mail is None


async def test_a_notice_follows_its_sender_through_a_rename(engine) -> None:
    async with (
        serving(app_for(engine), OpenAIMock()) as served,
        served.mcp(IN_WORK) as client,
    ):
        first = await call(
            client, "join", namespace="cluster", member_id=ALICE, title="Fix the docs"
        )
        await join(client, BOB, "bob")
        sent = await call(
            client,
            "send_message",
            to="cluster/bob",
            message="ping",
            wait_seconds=0,
            member_id=ALICE,
        )
        # Alice's title moves on, and a new session takes her old name.
        renamed = await call(
            client, "join", namespace="cluster", member_id=ALICE, title="Ship the docs"
        )
        taker = await call(
            client,
            "join",
            namespace="cluster",
            member_id="claude:carol",
            title="Fix the docs",
        )
        # Bob answers the address the mail showed him: Alice's old one.
        answered = await call(
            client,
            "send_message",
            to=first["address"],
            message="pong",
            member_id=BOB,
        )
        alice = await Inbox(client, renamed["next"]).arrives()
        carol = await Inbox(client, taker["next"]).read()
    assert renamed["address"] != first["address"] == taker["address"]
    assert (answered["task_id"], answered["state"]) == (sent["task_id"], "completed")
    assert (alice["task_id"], alice["state"], alice["text"]) == (
        sent["task_id"],
        "completed",
        "pong",
    )
    assert carol is None
