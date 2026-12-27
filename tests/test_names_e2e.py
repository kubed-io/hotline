"""End to end, a name over MCP (MCP-37, MCP-41, MAIL-23): many connections under one
name send at once and each answers only its own task, and a send never needs its
inbox. The real composition, its lifespan and Docket worker, and the real
``openai_responses`` backend speaking to ``OpenAIMock``.

Nothing inside Hotline is faked: the only overrides are the backend's HTTP client
and, in one test, a store that fails every inbox write.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from kubed.mcp import QuickMCP
from kubed.mcp.store import Store, StoreUnavailable

from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import Inboxes
from kubed.hotline.hub.records import inbox_record_key
from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import AGENTS, ENDS, TOOL, config, serving, stored

pytestmark = pytest.mark.unit

RUNNER = {"Hotline-Agent": "runner"}
# Its identity: every connection here is one client, ``other``, with no sign-in
# (AUTH-3), so one caller.
RUNNER_ID = "default/runner@.other"
# An agent that asks an approval of every "deploy", so its task waits on an answer.
ECHO = {
    "name": "echo",
    "description": "Asks before it deploys.",
    "backend": "openai",
    "model": "gpt-5",
    "body": {"tools": [TOOL]},
}


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app({**config(engine), "agents": [*AGENTS, ECHO]})


async def test_runner_sends_from_many_connections(app) -> None:
    async with serving(app, OpenAIMock()) as served:

        async def ask() -> dict[str, Any]:
            async with served.mcp(RUNNER, mode="legacy") as client:
                sent = await client.call_tool(
                    "send_message", {"to": "echo", "message": "deploy"}
                )
            return sent.structured_content

        async with asyncio.timeout(ENDS):
            asked = await asyncio.gather(ask(), ask(), ask())
            ids = [a["task_id"] for a in asked]
            answered = []
            for n, out in enumerate(asked):
                [pending] = out["pending_inputs"]
                answer = {
                    "to": "echo",
                    "task_id": out["task_id"],
                    "inputs": {pending["input_id"]: True},
                }
                async with served.mcp(RUNNER, mode="legacy") as client:
                    done = await client.call_tool("send_message", answer)
                answered.append(done.structured_content)
                later = [(await stored(app, i, RUNNER_ID)).state for i in ids[n + 1 :]]
                assert later == [TaskState.INPUT_REQUIRED] * len(later)
    assert len(set(ids)) == 3
    assert [a["state"] for a in asked] == ["input_required"] * 3
    assert [(d["task_id"], d["state"], d["message"]) for d in answered] == [
        (i, "completed", "deployed") for i in ids
    ]


async def test_a_lapsed_sender_sends_again_at_once(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    hello = {"to": "assistant", "message": "hi"}
    async with serving(app, OpenAIMock()) as served:
        inboxes = await app.resolve(Inboxes)
        store = await app.resolve(Store)
        async with asyncio.timeout(ENDS):
            async with served.mcp(RUNNER, mode="legacy") as client:
                first = await client.call_tool("send_message", hello)
            assert await inboxes.exists(DEFAULT_TENANT, RUNNER_ID)
            # The record lapses while this replica's throttle still holds it written.
            await store.delete(inbox_record_key(DEFAULT_TENANT, RUNNER_ID))
            async with served.mcp(RUNNER, mode="legacy") as client:
                again = await client.call_tool("send_message", hello)

            real = store.update

            async def update(key: str, *args: Any, **kwargs: Any) -> Any:
                if ":inbox:" in key or key.endswith(":idx:inboxes"):
                    raise StoreUnavailable("the store is down")
                return await real(key, *args, **kwargs)

            with monkeypatch.context() as patched:
                patched.setattr(store, "update", update)
                async with served.mcp({"Hotline-Agent": "ci"}, mode="legacy") as c:
                    failed = await c.call_tool("send_message", hello)
            assert not await inboxes.exists(DEFAULT_TENANT, "default/ci@.other")
    for sent in (first, again, failed):
        assert sent.structured_content["state"] == "completed"
