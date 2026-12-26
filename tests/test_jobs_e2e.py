"""Background jobs end to end (BCK-32, BCK-33, STA-12, STA-19): the real composition,
its lifespan and Docket worker, and the real ``openai_responses`` backend speaking to
``OpenAIMock``, or to ``N8nMock``. A pending job holds no worker, and its checks alone
bring its result. Each test takes ``engine``, so it runs on the memory engine and,
with a Redis at hand, on Redis too."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp import Client

from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import N8nMock, OpenAIMock
from tests.served import (
    AGENTS,
    ENDS,
    N8N_AGENTS,
    config,
    n8n_config,
    serving,
    stored,
)

pytestmark = pytest.mark.unit


def with_agents(store: dict[str, Any], agents: list[dict[str, Any]]) -> dict[str, Any]:
    return {**config(store), "agents": agents}


def timed(agent: dict[str, Any], timeout: float) -> dict[str, Any]:
    return {**agent, "timeout": timeout}


async def send(client: Client, to: str, message: str, wait: float) -> dict[str, Any]:
    """``send_message`` on path B, waiting ``wait`` seconds."""
    arguments = {"to": to, "message": message, "wait_seconds": wait}
    return (await client.call_tool("send_message", arguments)).structured_content


async def test_a_job_longer_than_one_request_completes_by_checks(
    engine, fast_checks, record_testsuite_property
) -> None:
    """``timeout`` bounds one request, never the job (BCK-14): the job runs 2 s, four
    times the agent's ``timeout`` of 0.5 s, and its checks bring the result. Both
    figures are the real-time contract here."""
    agents = [timed(a, 0.5) if a["name"] == "worker" else a for a in AGENTS]
    app, mock = create_app(with_agents(engine, agents)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            asyncio.get_running_loop().call_later(2.0, mock.finish, "resp_1")
            out = await send(client, "worker", "work", ENDS)
        seen = list(mock.requests)
    checks = [r for r in seen if r.method == "GET"]
    record_testsuite_property("checks_of_a_two_second_job", len(checks))
    assert (out["state"], out["message"]) == ("completed", "done")
    # One create, and no cancel.
    assert [r.path for r in seen if r.method == "POST"] == ["/v1/responses"]
    assert len(checks) > 1
    assert {r.path for r in checks} == {"/v1/responses/resp_1"}


async def test_background_jobs_past_concurrency_never_delay_another_agent(
    engine, fast_checks
) -> None:
    """25 background jobs held unfinished, past the worker's 20 slots
    (``tasks.concurrency``), each checked every 0.2 s: none holds a slot, so a send to
    another agent completes in its wait (STA-12, STA-19)."""
    app, mock = create_app(config(engine)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = [await send(client, "worker", f"job {n}", 0) for n in range(25)]

            async def all_pending() -> bool:
                records = [await stored(app, s["task_id"]) for s in sent]
                return all(r.job is not None for r in records)

            await until(all_pending, timeout=ENDS)
            other = await send(client, "assistant", "hi", ENDS)
            held = [await stored(app, s["task_id"]) for s in sent]
    assert (other["state"], other["message"]) == ("completed", "turn 1")
    assert {(r.state, r.runner_key) for r in held} == {(TaskState.WORKING, None)}
    assert len({r.job for r in held}) == 25


async def test_a_slow_agent_with_its_own_timeout_outlasts_its_neighbour(
    engine,
) -> None:
    """Both agents share one n8n backend, which holds every request 1 s: ``slow``'s
    own ``timeout`` of 3 s outlasts it, and ``assistant``'s 0.5 s does not (BCK-14).
    The hold and both timeouts are the real-time contract here."""
    [assistant] = N8N_AGENTS
    agents = [timed(assistant, 0.5), {**timed(assistant, 3), "name": "slow"}]
    app, mock = create_app({**n8n_config(engine), "agents": agents}), N8nMock()
    mock.delay = 1.0
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            slow, quick = await asyncio.gather(
                send(client, "slow", "hi", ENDS), send(client, "assistant", "hi", ENDS)
            )
    assert (slow["state"], slow["message"]) == ("completed", "turn 1 of conv_1")
    assert (quick["state"], quick["status_message"]) == (
        "failed",
        "the agent did not answer within 0.5 s",
    )
