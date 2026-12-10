"""A2A 1.0 conformance: the A2A project's own SDK client (a2a-sdk) reads Hotline's
Agent Card and speaks to its JSON-RPC endpoint (A2A-16).

The SDK runs over a classic ``httpx.AsyncClient`` on the app's ASGI transport, which
hands over a response only once the app has returned it, so a stream is read whole.
The one test that must act between a stream's events runs it over ``httpx2`` and
``StreamingASGITransport`` instead, which a2a-sdk also takes.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

pytest.importorskip("a2a.client")

import httpx
import httpx2
from a2a.client import A2ACardResolver, Client, ClientConfig, ClientFactory
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    GetTaskPushNotificationConfigRequest,
    GetTaskRequest,
    ListTasksRequest,
    Message,
    Part,
    PushNotificationNotSupportedError,
    Role,
    SendMessageRequest,
    StreamResponse,
    SubscribeToTaskRequest,
    Task,
    TaskState,
    UnsupportedOperationError,
)
from google.protobuf.json_format import MessageToDict
from google.protobuf.struct_pb2 import Value
from kubed.mcp import QuickMCP

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import DEFAULT_TENANT, TaskNotFound
from kubed.hotline.domain import TaskState as HotlineState
from kubed.hotline.main import create_app
from tests.conftest import AGENTS, BACKENDS
from tests.fakes import completed, pending, until, wire
from tests.streaming_asgi import StreamingASGITransport

pytestmark = pytest.mark.unit

BASE = "http://test"
AGENT = f"{BASE}/agents/default/assistant"
# Every bounded wait in this module: none of them is an assertion on timing.
ENDS = 5.0


@pytest.fixture
def app(engine) -> QuickMCP:
    return create_app({**engine, "backends": BACKENDS, "agents": AGENTS})


@pytest.fixture
async def http(app, hub) -> AsyncIterator[httpx.AsyncClient]:
    """A classic httpx client of ``app``, as a2a-sdk takes one, made once ``hub``
    has put its fakes in."""
    transport = httpx.ASGITransport(app=app.server.http_app())
    async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
        yield client


HttpClient = httpx.AsyncClient | httpx2.AsyncClient


async def card_of(http: HttpClient, tenant: str | None = None) -> AgentCard:
    """The card, as the SDK's resolver reads it from the agent's well-known path, in
    ``tenant`` when given."""
    kwargs = {} if tenant is None else {"headers": {"Hotline-Tenant": tenant}}
    return await A2ACardResolver(http, AGENT).get_agent_card(http_kwargs=kwargs)


async def client_of(
    http: HttpClient, tenant: str | None = None, **settings: Any
) -> Client:
    """The SDK's client, built from the card; non-streaming unless ``settings`` say."""
    config = ClientConfig(httpx_client=http, **{"streaming": False, **settings})
    return ClientFactory(config).create(await card_of(http, tenant))


def user(*parts: Part, task_id: str = "") -> Message:
    return Message(
        role=Role.ROLE_USER,
        message_id="m1",
        parts=list(parts) or [Part(text="hello")],
        task_id=task_id,
    )


async def send(client: Client, message: Message) -> list[StreamResponse]:
    async with asyncio.timeout(ENDS):
        return [
            e async for e in client.send_message(SendMessageRequest(message=message))
        ]


def task_in(events: list[StreamResponse]) -> Task:
    """The one task a non-streaming send yields."""
    [event] = events
    assert event.WhichOneof("payload") == "task", event
    return event.task


def state_of(event: StreamResponse) -> int:
    kind = event.WhichOneof("payload")
    return (event.task if kind == "task" else event.status_update).status.state


def data_of(data: dict[str, Any]) -> Value:
    """A data part's value: a JSON object, as protobuf holds one."""
    value = Value()
    value.struct_value.update(data)
    return value


def texts_of(message: Message) -> list[str]:
    return [p.text for p in message.parts if p.WhichOneof("content") == "text"]


def assert_answered(events: list[StreamResponse]) -> None:
    """The stream ends as a default client reads the agent's answer: a completed
    status update whose message is the agent's message."""
    last = events[-1]
    assert last.WhichOneof("payload") == "status_update", last
    assert last.status_update.status.state == TaskState.TASK_STATE_COMPLETED
    assert last.status_update.status.message.role == Role.ROLE_AGENT
    assert texts_of(last.status_update.status.message) == ["hi"]


async def test_the_sdk_reads_the_card_and_sends(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi")]
    card = await card_of(http)
    assert card.name == "assistant"
    [interface] = [
        i for i in card.supported_interfaces if i.protocol_binding == "JSONRPC"
    ]
    assert interface.url == f"{AGENT}/a2a"
    assert interface.protocol_version.startswith("1.0")

    client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(
        card
    )
    task = task_in(await send(client, user()))
    assert task.status.state == TaskState.TASK_STATE_COMPLETED
    assert task.status.message.role == Role.ROLE_AGENT
    assert texts_of(task.status.message) == ["hi"]
    assert task.history[-1].role == Role.ROLE_AGENT
    assert texts_of(task.history[-1]) == ["hi"]
    assert scripted.sent == ["hello"]


async def test_the_sdk_streams(app, hub, docket, scripted) -> None:
    """The backend is held until the SDK has the stream's first event, so that event
    is the task still in flight and its completion comes as a status update. Acting
    between events needs each one as it is sent: ``StreamingASGITransport``."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("hi")]
    events: list[StreamResponse] = []
    transport = StreamingASGITransport(app.server.http_app())
    async with (
        asyncio.timeout(ENDS),
        httpx2.AsyncClient(transport=transport, base_url=BASE) as http,
    ):
        client = await client_of(http, streaming=True)
        async for event in client.send_message(SendMessageRequest(message=user())):
            events.append(event)
            scripted.gate.set()
        await asyncio.gather(*docket.tasks.values())

    kinds = [e.WhichOneof("payload") for e in events]
    assert kinds[0] == "task"
    assert state_of(events[0]) in (
        TaskState.TASK_STATE_SUBMITTED,
        TaskState.TASK_STATE_WORKING,
    )
    task_id = events[0].task.id
    assert set(kinds[1:]) == {"status_update"}, kinds
    assert {e.status_update.task_id for e in events[1:]} == {task_id}
    assert_answered(events)
    assert scripted.sent == ["hello"]


async def test_the_sdk_streams_over_classic_httpx(
    http, hub, docket, scripted, monkeypatch
) -> None:
    """Classic httpx reads the stream whole, so the test can't act on its first
    event. The backend is held instead until the stream, its first frame sent, waits
    on the task: the completion then comes as a status update."""
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("hi")]
    waiting = hub.wait

    async def wait(*args: Any, **kwargs: Any) -> Any:
        scripted.gate.set()
        return await waiting(*args, **kwargs)

    monkeypatch.setattr(hub, "wait", wait)
    client = await client_of(http, streaming=True)
    async with asyncio.timeout(ENDS):
        events = await send(client, user())
        await asyncio.gather(*docket.tasks.values())

    assert events[0].WhichOneof("payload") == "task"
    assert_answered(events)
    assert scripted.sent == ["hello"]


async def test_the_sdk_gets_and_cancels(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("late")]
    # ``polling`` sends ``returnImmediately``, so the send answers before the turn.
    client = await client_of(http, polling=True)
    task_id = task_in(await send(client, user())).id
    # The backend has the turn, so cancelling it reaches a working task.
    await until(lambda: scripted.sent, timeout=ENDS)

    async with asyncio.timeout(ENDS):
        got = await client.get_task(GetTaskRequest(id=task_id))
    assert got.id == task_id
    assert got.status.state == TaskState.TASK_STATE_WORKING
    assert texts_of(got.history[0]) == ["hello"]

    async with asyncio.timeout(ENDS):
        cancelled = await client.cancel_task(CancelTaskRequest(id=task_id))
    assert cancelled.id == task_id
    assert TaskState.Name(cancelled.status.state) == "TASK_STATE_CANCELED"

    scripted.gate.set()
    async with asyncio.timeout(ENDS):
        await asyncio.gather(*docket.tasks.values(), return_exceptions=True)
        after = await client.get_task(GetTaskRequest(id=task_id))
    assert after.status.state == TaskState.TASK_STATE_CANCELED


async def test_the_sdk_reads_push_config_as_not_supported(http) -> None:
    client = await client_of(http)
    request = GetTaskPushNotificationConfigRequest(task_id="tsk_1", id="c1")
    async with asyncio.timeout(ENDS):
        with pytest.raises(PushNotificationNotSupportedError):
            await client.get_task_push_notification_config(request)


async def test_the_sdk_reads_a_finished_task_as_unsupported(
    http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi")]
    client = await client_of(http)
    async with asyncio.timeout(ENDS):
        done = task_in(await send(client, user()))
        with pytest.raises(UnsupportedOperationError):
            await send(client, user(task_id=done.id))


async def test_the_sdk_answers_an_approval(http, hub, docket, scripted) -> None:
    wire(docket, hub)
    scripted.results = [
        TurnResult(state=HotlineState.INPUT_REQUIRED, pending_inputs=pending("call-1")),
        completed("done"),
    ]
    client = await client_of(http)
    asked = task_in(await send(client, user()))
    assert asked.status.state == TaskState.TASK_STATE_INPUT_REQUIRED
    # A real client reads the pending input's id from the status message's data part.
    [data] = [
        MessageToDict(p.data)
        for p in asked.status.message.parts
        if p.WhichOneof("content") == "data"
    ]
    assert data["valueSchema"] == {"type": "boolean", "title": "May I?"}
    answers: dict[str, Any] = {"inputs": {data["inputId"]: True}}
    answer = user(Part(data=data_of(answers)), task_id=asked.id)

    done = task_in(await send(client, answer))
    assert done.id == asked.id
    assert done.status.state == TaskState.TASK_STATE_COMPLETED
    assert scripted.answered == [("call-1", True, None)]


# --- The tenant a card declares (TNT-10, TNT-6) ---


async def test_the_sdk_client_echoes_the_tenant_a_card_declares(
    app, http, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.results = [completed("hi"), completed("again")]
    work_card = await card_of(http, "work")
    assert {i.tenant for i in work_card.supported_interfaces} == {"work"}
    assert {i.tenant for i in (await card_of(http)).supported_interfaces} == {""}

    in_work = await client_of(http, "work")
    in_default = await client_of(http)
    task_id = task_in(await send(in_work, user())).id
    assert (await hub.get("work", "default/a2a", task_id)).tenant == "work"
    with pytest.raises(TaskNotFound):
        await hub.get(DEFAULT_TENANT, "default/a2a", task_id)

    async with asyncio.timeout(ENDS):
        got = await in_work.get_task(GetTaskRequest(id=task_id))
        listed = await in_work.list_tasks(ListTasksRequest())
        with pytest.raises(Exception, match="not found"):
            await in_default.get_task(GetTaskRequest(id=task_id))
        assert task_id not in [
            t.id for t in (await in_default.list_tasks(ListTasksRequest())).tasks
        ]
    assert got.id == task_id
    assert task_id in [t.id for t in listed.tasks]

    # A client of the default card sends no tenant: its task is the default's.
    other = task_in(await send(in_default, user())).id
    assert (
        await hub.get(DEFAULT_TENANT, "default/a2a", other)
    ).tenant == DEFAULT_TENANT
    with pytest.raises(TaskNotFound):
        await hub.get("work", "default/a2a", other)


async def test_the_sdk_cancels_and_streams_in_the_cards_tenant(
    app, hub, docket, scripted
) -> None:
    wire(docket, hub)
    scripted.gate = asyncio.Event()
    scripted.results = [completed("late"), completed("hi")]
    transport = StreamingASGITransport(app.server.http_app())
    async with (
        asyncio.timeout(ENDS),
        httpx2.AsyncClient(transport=transport, base_url=BASE) as http,
    ):
        polling = await client_of(http, "work", polling=True)
        task_id = task_in(await send(polling, user())).id
        await until(lambda: scripted.sent, timeout=ENDS)
        watched: list[StreamResponse] = []
        streaming = await client_of(http, "work", streaming=True)
        async for event in streaming.subscribe(SubscribeToTaskRequest(id=task_id)):
            watched.append(event)
            if len(watched) == 1:
                cancelled = await polling.cancel_task(CancelTaskRequest(id=task_id))
                assert TaskState.Name(cancelled.status.state) == "TASK_STATE_CANCELED"
                scripted.gate.set()
        await asyncio.gather(*docket.tasks.values(), return_exceptions=True)
        assert watched[0].task.id == task_id
        assert (await hub.get("work", "default/a2a", task_id)).tenant == "work"
        with pytest.raises(Exception, match="not found"):
            other = await client_of(http, streaming=True)
            await other.subscribe(SubscribeToTaskRequest(id=task_id)).__anext__()
