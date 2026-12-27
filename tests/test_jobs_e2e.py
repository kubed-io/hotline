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

from kubed.hotline import components
from kubed.hotline.domain import DEFAULT_TENANT, TaskState
from kubed.hotline.hub import TaskRecords
from kubed.hotline.main import create_app
from tests.fakes import CALLER, until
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
    engine, fast_checks, monkeypatch
) -> None:
    """25 background jobs held unfinished, past the worker's 20 slots
    (``TASK_WORKERS`` lowered to 20), each checked every 0.2 s: none holds a slot, so a
    send to another agent completes in its wait (STA-12, STA-19)."""
    monkeypatch.setattr(components, "TASK_WORKERS", 20)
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
    assert slow["state"] == "completed"
    assert slow["message"].startswith("turn 1 of conv_1")
    assert (quick["state"], quick["status_message"]) == (
        "failed",
        "the agent did not answer within 0.5 s",
    )


async def test_a2a_send_to_a_background_agent_completes_by_an_event(
    engine, slow_checks
) -> None:
    """A2A's door end to end (BCK-35): ``GetTask`` reads ``working`` while the job
    waits, OpenAI's id-only signed event arms a check at once, and ``GetTask`` then
    reads ``completed``. The first scheduled check is a minute out, so only the event
    can have brought it."""
    from a2a.types import GetTaskRequest
    from a2a.types import TaskState as A2AState

    from tests.a2a_sdk import a2a_client, a2a_send
    from tests.test_job_events import event, signed, signed_config

    app, mock = create_app(signed_config(engine)), OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            _, client = await a2a_client(served.http, "worker", polling=True)
            task = await a2a_send(client, "work")

            async def pending() -> bool:
                return (await stored(app, task.id, "default/a2a")).job == "resp_1"

            await until(pending, timeout=ENDS)
            waiting = await client.get_task(GetTaskRequest(id=task.id))
            mock.finish("resp_1")
            body = event()
            reply = await served.http.post(
                "/backends/openai/events", content=body, headers=signed(body)
            )

            async def done() -> bool:
                record = await stored(app, task.id, "default/a2a")
                return record.state == TaskState.COMPLETED

            await until(done, timeout=ENDS)
            read = await client.get_task(GetTaskRequest(id=task.id))
        gets = [r for r in mock.requests if r.method == "GET"]
    assert A2AState.Name(waiting.status.state) == "TASK_STATE_WORKING"
    assert reply.status_code == 200
    assert A2AState.Name(read.status.state) == "TASK_STATE_COMPLETED"
    assert len(gets) == 1


async def test_a_job_past_its_limit_fails_and_the_agent_is_told(engine) -> None:
    """The job limit end to end (BCK-34, BCK-16): ``worker``'s own ``job_timeout`` of
    0.5 s (the real-time contract here) runs out on the real Docket, the task fails
    with BCK-34's text, and the agent's API hears one cancel."""
    agents = [{**a, "job_timeout": 0.5} if a["name"] == "worker" else a for a in AGENTS]
    app, mock = create_app(with_agents(engine, agents)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            task_id = (await send(client, "worker", "work", 0))["task_id"]

            async def failed() -> bool:
                return (await stored(app, task_id)).state == TaskState.FAILED

            await until(failed, timeout=ENDS)
            await until(lambda: mock.cancelled, timeout=ENDS)
            record = await stored(app, task_id)
            mailed = await (await app.resolve(TaskRecords)).outcomes(
                DEFAULT_TENANT, f"default/{CALLER}"
            )
        told = list(mock.cancelled)
    assert record.status_message == "the agent did not finish within 0.5 s"
    assert record.pending_inputs == []
    assert told == ["resp_1"]
    # MAIL-34: the send returned the task still working, so its end is mailed.
    assert [(r.task_id, r.state) for r in mailed] == [(task_id, TaskState.FAILED)]


async def test_a_pending_job_holds_no_turn_place(engine) -> None:
    """With one place, a job left pending at the backend keeps none: a send to
    another agent completes at once (STA-12)."""
    app, mock = create_app(config(engine, max_running_turns=1)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            job = await send(client, "worker", "work", 0)

            async def pending() -> bool:
                return (await stored(app, job["task_id"])).job is not None

            await until(pending, timeout=ENDS)
            # A place kept by the pending job would block this send past 5 s.
            async with asyncio.timeout(5):
                other = await send(client, "assistant", "hi", 5)
    assert (other["state"], other["message"]) == ("completed", "turn 1")
