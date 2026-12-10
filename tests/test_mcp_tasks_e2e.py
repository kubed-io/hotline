"""End to end over MCP tasks and inputs (#100): an input's timeout, and the MCP task
that outlives it. The real composition, its lifespan and Docket worker, and the real
``openai_responses`` backend speaking to ``OpenAIMock``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client. Each
test takes ``engine``, so it runs on the memory engine and, with a Redis at hand, on
Redis too. What the mock saw is read inside ``serving``: leaving it releases whatever
the mock still holds.
"""

from __future__ import annotations

import pytest
from fastmcp_tasks.client import call_tool_task

from kubed.hotline.main import create_app
from tests.mock_backends import OpenAIMock
from tests.served import config, serving

pytestmark = pytest.mark.unit


async def test_a_task_lives_past_its_input_timeout(engine) -> None:
    app = create_app(config(engine, input_timeout=1200))
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        task = await call_tool_task(
            client, "send_message", {"to": "assistant", "message": "hi"}
        )
        ttl = task.create_result.ttl_ms
        await task.result()
    assert ttl == 1_500_000
