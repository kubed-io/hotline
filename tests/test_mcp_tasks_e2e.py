"""End to end over MCP tasks and inputs (#100): an input's timeout, and the MCP task
that outlives it. The real composition, its lifespan and Docket worker, and the real
``openai_responses`` backend speaking to ``OpenAIMock``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client. Each
test takes ``engine``, so it runs on the memory engine and, with a Redis at hand, on
Redis too. What the mock saw is read inside ``serving``: leaving it releases whatever
the mock still holds.
"""

from __future__ import annotations

import asyncio

import pytest
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.domain import TaskRecord, TaskState
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import ENDS, config, serving, stored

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
    on. Until #100's Task 5 it answers with today's decision="approve"; Task 5
    switches it to inputs."""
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
            answer = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "decision": "approve",
            }
            done = (await client.call_tool("send_message", answer)).structured_content
        await asyncio.sleep(1.5)
        record = await stored(app, asked["task_id"])
    assert asked["state"] == "input_required"
    assert (done["state"], record.state) == ("completed", TaskState.COMPLETED)
