"""End to end over MCP tasks and inputs (#100): an input's timeout, the MCP task
that outlives it, ``send_message``'s ``inputs`` and ``cancel_task``. The real composition, its lifespan and Docket worker, and the real
``openai_responses`` backend speaking to ``OpenAIMock``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client. Each
test takes ``engine``, so it runs on the memory engine and, with a Redis at hand, on
Redis too. What the mock saw is read inside ``serving``: leaving it releases whatever
the mock still holds.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP, ToolError

from kubed.hotline.domain import TaskRecord, TaskState
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import N8nMock, OpenAIMock, Seen
from tests.served import ENDS, config, n8n_config, posts, serving, stored

pytestmark = pytest.mark.unit


async def settles(app: QuickMCP, task_id: str, state: TaskState) -> TaskRecord:
    """The task as stored, once it is in ``state``."""

    async def reached() -> bool:
        return (await stored(app, task_id)).state == state

    await until(reached, timeout=ENDS)
    return await stored(app, task_id)


async def test_a_task_lives_past_its_input_timeout(engine) -> None:
    app = create_app(config(engine, input_timeout=1200))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        ttl = task.create_result.ttl_ms
        await task.result()
    assert ttl == 1_500_000


# The input timeout (STA-16), on path B; Task 6 adds path A.


async def test_an_unanswered_input_fails_on_path_b(engine) -> None:
    app = create_app(config(engine, input_timeout=1))
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(mode="legacy") as client,
    ):
        sent = await client.call_tool(
            "send_message", {"to": "deployer", "message": "deploy"}
        )
        asked = sent.structured_content
        record = await settles(app, asked["task_id"], TaskState.FAILED)
    assert asked["state"] == "input_required"
    assert (record.status_message, record.pending_inputs) == (
        "no answer to its input in time; send again",
        [],
    )


async def test_a_lapse_after_the_answer_changes_nothing(engine) -> None:
    """Review Focus 4: the timer of an answered input fires and finds the task moved
    on."""
    app = create_app(config(engine, input_timeout=1))
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            [pending] = asked["pending_inputs"]
            answer = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "inputs": {pending["input_id"]: True},
            }
            done = (await client.call_tool("send_message", answer)).structured_content
        await asyncio.sleep(1.5)
        record = await stored(app, asked["task_id"])
    assert asked["state"] == "input_required"
    assert (done["state"], record.state) == ("completed", TaskState.COMPLETED)


# send_message answers with inputs (MCP-8, MCP-11, MCP-35), on path B.


def approvals(mock: N8nMock) -> list[Seen]:
    return [r for r in mock.requests if "/approvals/" in r.path]


async def test_send_message_answers_with_inputs(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            [pending] = asked["pending_inputs"]
            answer = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "inputs": {pending["input_id"]: False},
                "message": "not today",
            }
            done = (await client.call_tool("send_message", answer)).structured_content
        seen = posts(mock)
    assert pending["value_schema"]["type"] == "boolean"
    assert pending["required"] is True
    assert asked["status_message"] == (
        f"Waiting for input: call send_message(to='deployer', "
        f"task_id='{asked['task_id']}', inputs={{'{pending['input_id']}': "
        "true|false}); a reply without inputs accepts them all."
    )
    [item] = [i for i in seen[1].json["input"] if i["type"] == "mcp_approval_response"]
    assert (item["approve"], item["reason"]) == (False, "not today")
    assert (done["task_id"], done["state"]) == (asked["task_id"], "completed")


async def test_send_message_answers_two_inputs_at_once(engine) -> None:
    """n8n's two approvals: the prompt names both, and one call answers both."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "assistant", "message": "send an email"}
            )
            asked = sent.structured_content
            answer = {
                "to": "assistant",
                "task_id": asked["task_id"],
                "inputs": {"call-1": True, "call-2": False},
                "message": "not now",
            }
            done = (await client.call_tool("send_message", answer)).structured_content
        sent_approvals = approvals(mock)
    assert asked["status_message"] == (
        f"Waiting for input: call send_message(to='assistant', "
        f"task_id='{asked['task_id']}', inputs={{'call-1': true|false, "
        "'call-2': true|false}); a reply without inputs accepts them all."
    )
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": False, "reason": "not now"}),
    ]
    assert done["state"] == "completed"


async def test_a_bare_reply_approves(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            answer = {"to": "deployer", "task_id": asked["task_id"], "message": "ok"}
            done = (await client.call_tool("send_message", answer)).structured_content
        seen = posts(mock)
    [item] = [i for i in seen[1].json["input"] if i["type"] == "mcp_approval_response"]
    assert item["approve"] is True
    assert (done["state"], done["message"]) == ("completed", "deployed")


async def test_a_read_shows_the_schema(engine) -> None:
    app = create_app(config(engine))
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            task_id = sent.structured_content["task_id"]
            read = await client.read_resource(f"a2a://tasks/{task_id}")
    body = json.loads(read[0].text)
    [pending] = body["pending_inputs"]
    assert pending["value_schema"] == {"type": "boolean", "title": pending["prompt"]}
    assert (pending["kind"], pending["options"], pending["required"]) == (
        "approval",
        [],
        True,
    )
    assert body["status_message"].startswith("Waiting for input: call send_message(")


async def test_send_message_takes_no_decision(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            tools = {t.name: t for t in await client.list_tools()}
            with pytest.raises(ToolError):
                await client.call_tool(
                    "send_message",
                    {
                        "to": "deployer",
                        "task_id": asked["task_id"],
                        "decision": "approve",
                    },
                )
            record = await stored(app, asked["task_id"])
        seen = posts(mock)
    schema = tools["send_message"].input_schema
    assert "decision" not in schema["properties"]
    assert "input_id" not in schema["properties"]
    assert schema["properties"]["inputs"]["anyOf"][0]["type"] == "object"
    assert record.state == TaskState.INPUT_REQUIRED
    assert len(seen) == 1


# cancel_task (MCP-8), listed to a client without MCP tasks (MCP-4).


async def test_cancel_task_cancels(engine, fast_polls) -> None:
    app, mock = create_app(config(engine)), OpenAIMock(stuck=True)
    async with (
        serving(app, mock) as served,
        served.mcp(mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "worker", "message": "hi", "wait_seconds": 0}
            )
            task_id = sent.structured_content["task_id"]
            cancelled = await client.call_tool("cancel_task", {"task_id": task_id})
            with pytest.raises(ToolError) as again:
                await client.call_tool("cancel_task", {"task_id": task_id})
            record = await stored(app, task_id)
    out = cancelled.structured_content
    assert (out["task_id"], out["state"], out["status_message"]) == (
        task_id,
        "cancelled",
        "cancelled by the caller",
    )
    assert record.state == TaskState.CANCELLED
    assert str(again.value) == f"Task '{task_id}' is already cancelled."


@pytest.mark.parametrize(
    ("headers", "legacy", "listed"),
    [
        pytest.param({}, True, True, id="no-tasks-extension"),
        pytest.param({}, False, False, id="a-tasks-client"),
        pytest.param({"Hotline-Tasks": "off"}, False, True, id="tasks-off"),
        pytest.param(
            {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"},
            True,
            True,
            id="agents",
        ),
        pytest.param(
            {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"},
            False,
            False,
            id="agents-tasks-client",
        ),
        pytest.param({"Hotline-Tools": "off"}, True, False, id="off"),
    ],
)
async def test_cancel_task_is_listed_to_a_client_without_tasks(
    engine, headers: dict[str, str], legacy: bool, listed: bool
) -> None:
    app = create_app(config(engine))
    options: dict[str, Any] = {"mode": "legacy"} if legacy else {}
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(headers, **options) as client,
    ):
        names = {tool.name for tool in await client.list_tools()}
        with pytest.raises(ToolError) as missing:
            await client.call_tool("cancel_task", {"task_id": "tsk_x"})
    assert ("cancel_task" in names) is listed
    assert str(missing.value) == "Task 'tsk_x' not found."


@pytest.mark.parametrize(
    ("headers", "legacy", "cancel"),
    [
        pytest.param({}, True, "cancel it with cancel_task(task_id).", id="legacy"),
        pytest.param(
            {}, False, "cancel it with your client's task cancel.", id="tasks"
        ),
        pytest.param(
            {"Hotline-Tasks": "off"},
            False,
            "cancel it with cancel_task(task_id).",
            id="tasks-off",
        ),
        pytest.param(
            {"Hotline-Tools": "agents"},
            False,
            "cancel it with your client's task cancel.",
            id="agents-tasks",
        ),
        pytest.param(
            {"Hotline-Tools": "agents"},
            True,
            "cancel it with cancel_task(task_id).",
            id="agents-legacy",
        ),
    ],
)
async def test_the_working_line_names_the_cancel_the_client_has(
    engine, headers: dict[str, str], legacy: bool, cancel: str
) -> None:
    """MCP-20: a tasks handshake cancels with its client's task cancel; any other
    with cancel_task. Both fit in 800 characters with the longest caller behind a
    16-character prefix."""
    app = create_app(config(engine))
    options: dict[str, Any] = {"mode": "legacy"} if legacy else {}
    longest = {
        **headers,
        "Hotline-Agent": f"{'a' * 64}/{'b' * 64}",
        "Hotline-Resource-Prefix": "abcdefghijklmno+",
    }
    async with (
        serving(app, OpenAIMock()) as served,
        served.mcp(longest, **options) as client,
    ):
        text = client.instructions or ""
    assert cancel in text
    assert "decision='cancel'" not in text
    assert len(text) < 800, len(text)
