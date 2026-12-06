"""End to end over MCP and A2A (STA use case 3): the real composition, its lifespan
and Docket worker, and the real ``openai_responses`` backend speaking to
``OpenAIMock``. The A2A tests speak through the A2A project's own SDK client
(a2a-sdk) over ``Served.http``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client, and
the ``Turns.enqueue`` spy calls the real method. Each test takes ``engine``, so it
runs on the memory engine and, with a Redis at hand, on Redis too. What the mock saw
is read inside ``serving``: leaving it releases whatever the mock still holds.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
import pytest
from a2a.client import A2ACardResolver, Client, ClientConfig, ClientFactory
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    StreamResponse,
    Task,
    TaskStatus,
)
from a2a.types import TaskState as A2AState
from fastmcp_tasks.client import call_tool_task
from kubed.mcp import QuickMCP

from kubed.hotline.caller import A2A_ANONYMOUS, ANONYMOUS
from kubed.hotline.domain import TaskQuery, TaskRecord, TaskState
from kubed.hotline.hub import Hub, Turns
from kubed.hotline.main import create_app
from tests.fakes import until
from tests.mock_backends import OpenAIMock
from tests.served import BASE, ENDS, config, posts, serving

pytestmark = pytest.mark.unit


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app(config(engine))


@pytest.fixture
def queued(monkeypatch) -> list[tuple[str, int]]:
    """Every turn queued on Docket (path B); each goes on to the real method."""
    seen: list[tuple[str, int]] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, task_id: str, number: int) -> str:
        seen.append((task_id, number))
        return await real(self, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return seen


async def stored(app: QuickMCP, task_id: str, caller: str = ANONYMOUS) -> TaskRecord:
    return await (await app.resolve(Hub)).get(caller, task_id)


async def only_task(app: QuickMCP, agent: str) -> TaskRecord:
    """The caller's one task with ``agent``, once there is one."""
    hub = await app.resolve(Hub)
    found: list[TaskRecord] = []

    async def listed() -> bool:
        found[:] = (await hub.list_tasks(ANONYMOUS, TaskQuery(agent=agent))).tasks
        return bool(found)

    await until(listed, timeout=ENDS)
    [task] = found
    return task


async def ends_cancelled(app: QuickMCP, task_id: str) -> TaskRecord:
    async def cancelled() -> bool:
        return (await stored(app, task_id)).state == TaskState.CANCELLED

    await until(cancelled, timeout=ENDS)
    return await stored(app, task_id)


async def test_mcp_path_b_end_to_end(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "assistant", "message": "hi"}
            )
            out = sent.structured_content
            polled = await client.call_tool("get_task", {"task_id": out["task_id"]})
            read = await client.read_resource(f"task://{out['task_id']}")
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert queued == [(out["task_id"], 1)], "path B: queued on Docket"
    assert polled.structured_content == out
    resource = json.loads(read[0].text)
    assert resource == record.model_dump(mode="json", exclude={"backend_state"})
    assert (resource["task_id"], resource["state"]) == (out["task_id"], "completed")
    assert resource["messages"][-1]["parts"][0]["text"] == "turn 1"
    assert record.agent == "default/assistant"
    [post] = seen
    assert (post.json["input"], post.json["model"]) == ("hi", "gpt-5")


async def test_mcp_path_a_end_to_end(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hi"}
            )
            out = (await task.result()).structured_content
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert queued == [], "path A runs in its own execution"
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/assistant")
    assert len(seen) == 1


async def test_path_a_cancel_tells_the_backend(app, queued, fast_polls) -> None:
    mock = OpenAIMock(stuck=True)
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "worker", "message": "hi"}
            )
            await until(
                lambda: any(r.method == "GET" for r in mock.requests), timeout=ENDS
            )
            running = await only_task(app, "worker")
            await task.cancel()
            record = await ends_cancelled(app, running.task_id)
            await until(lambda: mock.cancelled, timeout=ENDS)
        cancelled, seen = list(mock.cancelled), posts(mock)
    assert record.status_message == "cancelled by the caller"
    assert cancelled == ["resp_1"]
    assert len(seen) == 1
    assert queued == []


async def test_path_a_cancel_closes_a_plain_turn(app, queued) -> None:
    """Review Focus 5: a turn with no response id yet is closed, never cancelled."""
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hang"}
            )
            await mock.arrived.wait()
            running = await only_task(app, "assistant")
            await task.cancel()
            record = await ends_cancelled(app, running.task_id)
            await until(lambda: mock.closed, timeout=ENDS)
        closed, cancelled, seen = mock.closed, list(mock.cancelled), posts(mock)
    assert record.status_message == "cancelled by the caller"
    assert closed
    assert cancelled == []
    assert len(seen) == 1
    assert queued == []


async def test_the_agents_mode_reaches_the_backend(app) -> None:
    mock = OpenAIMock()
    headers = {"Hotline-Tools": "agents", "Hotline-Agents": "assistant"}
    async with (
        serving(app, mock) as served,
        served.mcp(headers, mode="legacy") as client,
    ):
        async with asyncio.timeout(ENDS):
            names = [tool.name for tool in await client.list_tools()]
            sent = await client.call_tool("assistant", {"message": "hi"})
            out = sent.structured_content
            record = await stored(app, out["task_id"])
        seen = posts(mock)
    assert names == ["assistant", "get_task"]
    assert (out["state"], out["reply"]) == ("completed", "turn 1")
    assert record.agent == "default/assistant"
    assert len(seen) == 1


async def test_an_approval_round_trip_over_mcp(app, queued) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            sent = await client.call_tool(
                "send_message", {"to": "deployer", "message": "deploy"}
            )
            asked = sent.structured_content
            [pending] = asked["pending_inputs"]
            answer: dict[str, Any] = {
                "to": "deployer",
                "task_id": asked["task_id"],
                "input_id": pending["input_id"],
                "decision": "approve",
            }
            done = (await client.call_tool("send_message", answer)).structured_content
            record = await stored(app, asked["task_id"])
        seen = posts(mock)
    assert asked["state"] == "input_required"
    assert pending["input_id"].startswith("mcpr_")
    assert (done["task_id"], done["state"], done["reply"]) == (
        asked["task_id"],
        "completed",
        "deployed",
    )
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/deployer")
    assert queued == [(asked["task_id"], 1), (asked["task_id"], 2)]
    first, second = seen
    assert first.json["input"] == "deploy"
    [answered] = [
        i for i in second.json["input"] if i["type"] == "mcp_approval_response"
    ]
    assert answered["approve"] is True
    assert answered["approval_request_id"] == pending["input_id"]


# A2A: the a2a-sdk client over ``Served.http``. A request names no caller, so its
# tasks are ``A2A_ANONYMOUS``'s.

# The order a streamed task's states may come in: never earlier than the one before.
ORDER = {
    A2AState.TASK_STATE_SUBMITTED: 0,
    A2AState.TASK_STATE_WORKING: 1,
    A2AState.TASK_STATE_COMPLETED: 2,
}


async def a2a_client(
    http: httpx2.AsyncClient, agent: str, **settings: Any
) -> tuple[AgentCard, Client]:
    """``agent``'s card, as the SDK's resolver reads it, and the SDK's client built
    from it; non-streaming unless ``settings`` say."""
    card = await A2ACardResolver(
        http, f"{BASE}/agents/default/{agent}"
    ).get_agent_card()
    settings = {"streaming": False, **settings}
    return card, ClientFactory(ClientConfig(httpx_client=http, **settings)).create(card)


def said(text: str) -> SendMessageRequest:
    message = Message(role=Role.ROLE_USER, message_id="m1", parts=[Part(text=text)])
    return SendMessageRequest(message=message)


async def a2a_send(client: Client, text: str) -> Task:
    """The one task a non-streaming send yields."""
    [event] = [e async for e in client.send_message(said(text))]
    assert event.WhichOneof("payload") == "task", event
    return event.task


def texts_of(message: Message) -> list[str]:
    return [p.text for p in message.parts if p.WhichOneof("content") == "text"]


def status_of(event: StreamResponse) -> TaskStatus:
    kind = event.WhichOneof("payload")
    return (event.task if kind == "task" else event.status_update).status


async def test_a2a_json_rpc_end_to_end(app) -> None:
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            card, client = await a2a_client(served.http, "assistant")
            task = await a2a_send(client, "hi")
            got = await client.get_task(GetTaskRequest(id=task.id))
            listed = await client.list_tasks(ListTasksRequest())
            record = await stored(app, task.id, A2A_ANONYMOUS)
        seen = posts(mock)
    [interface] = [
        i for i in card.supported_interfaces if i.protocol_binding == "JSONRPC"
    ]
    assert interface.url == f"{BASE}/agents/default/assistant/a2a"
    assert task.status.state == A2AState.TASK_STATE_COMPLETED
    assert task.status.message.role == Role.ROLE_AGENT
    assert texts_of(task.status.message) == ["turn 1"]
    assert got == task
    assert [t.id for t in listed.tasks] == [task.id]
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/assistant")
    assert record.messages[-1].parts[0].text == "turn 1"
    [post] = seen
    assert post.json["input"] == "hi"


async def test_a2a_cancel_end_to_end(app, fast_polls) -> None:
    mock = OpenAIMock(stuck=True)
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            # ``polling`` sends ``returnImmediately``: the send answers at once.
            _, client = await a2a_client(served.http, "worker", polling=True)
            task = await a2a_send(client, "hi")
            await until(
                lambda: any(r.method == "GET" for r in mock.requests), timeout=ENDS
            )
            cancelled = await client.cancel_task(CancelTaskRequest(id=task.id))
            await until(lambda: mock.cancelled, timeout=ENDS)
            record = await stored(app, task.id, A2A_ANONYMOUS)
        told, seen = list(mock.cancelled), posts(mock)
    assert cancelled.id == task.id
    assert A2AState.Name(cancelled.status.state) == "TASK_STATE_CANCELED"
    assert (record.state, record.status_message) == (
        TaskState.CANCELLED,
        "cancelled by the caller",
    )
    assert told == ["resp_1"]
    assert len(seen) == 1


async def test_a2a_sse_end_to_end(app) -> None:
    """The turn is ``gated`` until the SDK has the stream's first event, so that
    event is the task in flight and the rest are its updates: ungated, the turn may
    settle before the stream's first read, and the stream is then that one task.
    ``Served.http`` hands each event over as it is sent."""
    mock = OpenAIMock()
    events: list[StreamResponse] = []
    async with serving(app, mock, streaming=True) as served:
        async with asyncio.timeout(ENDS):
            _, client = await a2a_client(served.http, "streamer", streaming=True)
            async for event in client.send_message(said("gated")):
                events.append(event)
                mock.gate.set()
            first = events[0]
            assert first.WhichOneof("payload") == "task", first
            record = await stored(app, first.task.id, A2A_ANONYMOUS)
        seen = posts(mock)
    task_id = first.task.id
    later = events[1:]
    kinds = [e.WhichOneof("payload") for e in later]
    assert kinds, "the task's updates follow it"
    assert set(kinds) <= {"status_update", "artifact_update"}, kinds
    for event, kind in zip(later, kinds, strict=True):
        assert getattr(event, kind).task_id == task_id, event
    # An artifact update carries no state.
    states = [
        status_of(e).state
        for e in events
        if e.WhichOneof("payload") != "artifact_update"
    ]
    names = [A2AState.Name(s) for s in states]
    assert ORDER[states[0]] < ORDER[A2AState.TASK_STATE_COMPLETED], names
    assert [ORDER[s] for s in states] == sorted(ORDER[s] for s in states), names
    # Every artifact the record has came in the first task or as an update.
    updates = kinds.count("artifact_update")
    assert len(first.task.artifacts) + updates == len(record.artifacts)
    assert kinds[-1] == "status_update", kinds
    last = status_of(events[-1])
    assert last.state == A2AState.TASK_STATE_COMPLETED
    assert last.message.role == Role.ROLE_AGENT
    assert texts_of(last.message) == ["Hello"]
    assert (record.state, record.agent) == (TaskState.COMPLETED, "default/streamer")
    [post] = seen
    assert (post.json["input"], post.json["stream"]) == ("gated", True)


async def test_a2a_blocking_send_returns_at_max_wait(engine) -> None:
    # ``max_wait`` must cover ``default_wait``, so both are cut.
    app = create_app(config(engine, default_wait=0.5, max_wait=0.5))
    mock = OpenAIMock()
    async with serving(app, mock) as served:
        async with asyncio.timeout(ENDS):
            _, client = await a2a_client(served.http, "assistant")
            task = await a2a_send(client, "gated")
            mock.gate.set()

            async def completed() -> bool:
                got = await client.get_task(GetTaskRequest(id=task.id))
                return got.status.state == A2AState.TASK_STATE_COMPLETED

            await until(completed, timeout=ENDS)
            got = await client.get_task(GetTaskRequest(id=task.id))
            record = await stored(app, task.id, A2A_ANONYMOUS)
        seen = posts(mock)
    assert task.status.state == A2AState.TASK_STATE_WORKING
    assert texts_of(got.status.message) == ["turn 1"]
    assert record.state == TaskState.COMPLETED
    assert len(seen) == 1
