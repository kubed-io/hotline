"""A member's whole mail path end to end (MBR-5, MAIL-3), in a named tenant: the real
composition, its lifespan and Docket worker. Every step goes through a door a real
client uses: the session joins, reads and answers over MCP as the ``hotline`` plugin
does (``join`` with its ``member_id``, the one-use read address, ``send_message``), its
presence lapses and it joins again, and the sender reads its task over MCP. Nothing reads the store, and no backend is
reached: mail runs no turn. Takes ``engine``."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client

from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import Served, config, serving

pytestmark = pytest.mark.unit

# The run's tenant (#58), named on every request: nothing here is in ``default``.
IN_WORK = {"Hotline-Tenant": "work"}
SENDER = {**IN_WORK, "Hotline-Agent": "dev/alice"}
SESSION = "claude:s-23"
# The presence must outlast the join and the send on a slow runner (#98), and still
# lapse well inside the bound.
TTL = 3
# The real `lapse:` timer fires a second after the TTL, and Docket's poll lags it.
LATE = 20.0


async def call(client: Client, tool: str, **arguments: Any) -> dict[str, Any]:
    """The tool's structured answer; a refusal raises ``ToolError``."""
    got = await client.call_tool(tool, arguments, raise_on_error=True)
    return dict(got.structured_content)


async def read(client: Client, uri: str) -> dict[str, Any]:
    [first, *_] = await client.read_resource(uri)
    return json.loads(first.text)


async def status(served: Served, address: str) -> str | None:
    """The status ``GET /agents`` lists for ``address`` in the tenant, or None."""
    reply = await served.http.get("/agents", headers=IN_WORK)
    assert reply.status_code == 200, reply.text
    listed = {
        f"{a['namespace']}/{a['name']}": a["status"] for a in reply.json()["agents"]
    }
    return listed.get(address)


async def test_a_member_joins_lapses_takes_its_mail_and_answers(engine) -> None:
    app = create_app(
        {
            **config(engine),
            "members": {
                "ttl": TTL,
                "join_ttl": TTL,
                "answer_timeout": 60,
            },
        }
    )
    mock = OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp(IN_WORK) as session,
        served.mcp(SENDER) as sender,
    ):
        async with asyncio.timeout(LATE):
            # 1. The session joins over MCP, as the plugin does at a prompt.
            joined = await call(
                session, "join", namespace="cluster", member_id=SESSION, name="docs"
            )
            key = joined["member_key"]

            # 2. Mail to it waits in its box.
            sent = await call(
                sender,
                "send_message",
                to="cluster/docs",
                message="ping",
                wait_seconds=0,
            )
            task_id = sent["task_id"]
            waiting = await read(sender, f"a2a://tasks/{task_id}")

            # 3. The idle session's presence lapses.
            async def offline() -> bool:
                return await status(served, "cluster/docs") == "offline"

            await until(offline, timeout=LATE)

            # 4. The session joins again at its prompt, and takes its mail through
            # the one-use read address, reading until null.
            back = await call(
                session, "join", namespace="cluster", member_id=SESSION, name="docs"
            )
            present = await status(served, "cluster/docs")
            taken = await read(session, back["next"])
            working = await read(sender, f"a2a://tasks/{task_id}")
            drained = await read(session, taken["next"])

            # 5. It answers by sending to whom the mail is from, proven by its
            # member_id: the sender's task completes with the answer.
            answered = await call(
                session,
                "send_message",
                to=taken["message"]["from"],
                message="pong",
                member_id=SESSION,
            )
            done = await read(sender, f"a2a://tasks/{task_id}")
    assert joined["address"] == "cluster/docs"
    assert (sent["state"], waiting["state"]) == ("submitted", "submitted")
    assert back["member_key"] == key
    assert present == "online"
    assert taken["message"] | {"id": "i", "context_id": "c"} == {
        "id": "i",
        "from": "dev/alice",
        "task_id": task_id,
        "context_id": "c",
        "text": "ping",
    }
    assert (taken["remaining"], working["state"]) == (0, "working")
    assert drained["message"] is None
    assert (answered["task_id"], answered["state"]) == (task_id, "completed")
    assert (done["state"], done["message"]) == ("completed", "pong")
