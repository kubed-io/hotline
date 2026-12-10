"""End to end over A2A with inputs (#100, MCP-35, A2A-9): a reply on a task waiting on
input is its answer, and an ``{inputs}`` data part answers several inputs at once. The
real composition, its lifespan and Docket worker, and the real ``openai_responses``
backend speaking to ``N8nMock``'s two approvals.

Nothing inside Hotline is faked: the only override is the backend's HTTP client. Each
test takes ``engine``, so it runs on the memory engine and, with a Redis at hand, on
Redis too. What the mock saw is read inside ``serving``.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import ANY

import pytest
from a2a.client import Client as A2AClient
from a2a.types import Message, Part, Role, SendMessageRequest, Task
from a2a.types import TaskState as A2AState
from google.protobuf import json_format
from google.protobuf.struct_pb2 import Value

from kubed.hotline.domain import TaskState
from kubed.hotline.main import create_app
from tests.a2a_client import rpc
from tests.a2a_sdk import a2a_client
from tests.mock_backends import N8nMock, Seen
from tests.served import n8n_config, serving, stored

pytestmark = pytest.mark.unit

CALLER = "default/a2a"
PATH = "/agents/default/assistant/a2a"


def data_of(data: dict[str, Any]) -> Value:
    value = Value()
    json_format.ParseDict(data, value)
    return value


async def a2a_send(
    client: A2AClient,
    text: str = "",
    *,
    task_id: str = "",
    data: dict[str, Any] | None = None,
) -> Task:
    """The one task a non-streaming send of ``text`` and ``data`` yields."""
    parts = [Part(text=text)] if text else []
    if data is not None:
        parts.append(Part(data=data_of(data)))
    message = Message(
        role=Role.ROLE_USER, message_id="m1", parts=parts, task_id=task_id
    )
    [event] = [
        e async for e in client.send_message(SendMessageRequest(message=message))
    ]
    assert event.WhichOneof("payload") == "task", event
    return event.task


def data_parts(task: Task) -> list[dict[str, Any]]:
    """The data parts of a task's status message: one per pending input."""
    return [
        json_format.MessageToDict(p.data)
        for p in task.status.message.parts
        if p.WhichOneof("content") == "data"
    ]


def approvals(mock: N8nMock) -> list[Seen]:
    return [r for r in mock.requests if "/approvals/" in r.path]


def called(seen: Seen) -> str:
    return seen.path.rsplit("/", 1)[1]


async def test_a2a_inputs_answer_two_approvals_in_one_reply(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        _, client = await a2a_client(served.http, "assistant")
        asked = await a2a_send(client, "send an email")
        parts = data_parts(asked)
        done = await a2a_send(
            client, task_id=asked.id, data={"inputs": {"call-1": True, "call-2": False}}
        )
        sent = approvals(mock)
    assert [p["valueSchema"] for p in parts] == [{"type": "boolean", "title": ANY}] * 2
    assert [(p["inputId"], p["required"], p["options"]) for p in parts] == [
        ("call-1", True, []),
        ("call-2", True, []),
    ]
    # A protobuf Struct keeps no key order, so the SDK's data part can't fix the
    # order of the answers: the backend's own tests pin ``answers`` order (BCK-11).
    assert sorted((called(r), r.json["approved"]) for r in sent) == [
        ("call-1", True),
        ("call-2", False),
    ]
    assert done.status.state == A2AState.TASK_STATE_COMPLETED


async def test_a2a_a_partial_reply_leaves_the_rest_pending(engine) -> None:
    """Review Focus 5: an input left out stays pending under its own id."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        _, client = await a2a_client(served.http, "assistant")
        asked = await a2a_send(client, "send an email")
        part = await a2a_send(
            client, task_id=asked.id, data={"inputs": {"call-1": True}}
        )
        record = await stored(app, asked.id, CALLER)
        sent = approvals(mock)
    assert part.status.state == A2AState.TASK_STATE_INPUT_REQUIRED
    assert [p["inputId"] for p in data_parts(part)] == ["call-2"]
    assert record.state == TaskState.INPUT_REQUIRED
    assert [p.input_id for p in record.pending_inputs] == ["call-2"]
    assert [(called(r), r.json) for r in sent] == [("call-1", {"approved": True})]


async def test_a2a_a_bare_reply_accepts_every_input(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        _, client = await a2a_client(served.http, "assistant")
        asked = await a2a_send(client, "send an email")
        done = await a2a_send(client, "go ahead", task_id=asked.id)
        sent = approvals(mock)
    assert [(called(r), r.json["approved"]) for r in sent] == [
        ("call-1", True),
        ("call-2", True),
    ]
    assert done.status.state == A2AState.TASK_STATE_COMPLETED


async def test_a2a_a_false_carries_the_reason(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        _, client = await a2a_client(served.http, "assistant")
        asked = await a2a_send(client, "send an email")
        await a2a_send(
            client,
            "not now",
            task_id=asked.id,
            data={"inputs": {"call-1": False, "call-2": False}},
        )
        sent = approvals(mock)
    assert [r.json for r in sent] == [{"approved": False, "reason": "not now"}] * 2


@pytest.mark.parametrize(
    ("inputs", "text"),
    [
        (
            {"call-9": True},
            "Task '{id}' has pending inputs call-1, call-2: pass an inputs data part "
            "with those keys.",
        ),
        ({"call-1": "yes"}, "Input 'call-1' takes true or false."),
    ],
)
async def test_a2a_a_wrong_input_is_refused_before_anything_is_sent(
    engine, inputs: dict[str, Any], text: str
) -> None:
    """Review Focus 5: a wrong key or value is refused before anything is written or
    sent."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served:
        _, client = await a2a_client(served.http, "assistant")
        asked = await a2a_send(client, "send an email")
        before = await stored(app, asked.id, CALLER)
        params = {
            "message": {
                "messageId": "m2",
                "role": "ROLE_USER",
                "taskId": asked.id,
                "parts": [{"data": {"inputs": inputs}}],
            }
        }
        answer = (await rpc(served.http, "SendMessage", params, path=PATH)).json()
        after = await stored(app, asked.id, CALLER)
        sent = approvals(mock)
    assert answer["error"] == {"code": -32602, "message": text.format(id=asked.id)}
    assert sent == []
    assert after == before
