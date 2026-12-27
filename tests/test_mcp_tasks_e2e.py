"""End to end over MCP tasks and inputs (#100): an input's timeout, the MCP task
that outlives it, ``send_message``'s ``inputs``, ``cancel_task``, and path A parked
at an input: one form, answered with ``tasks/update``. The real composition, its
lifespan and Docket worker, and the real ``openai_responses`` backend speaking to
``OpenAIMock`` or ``N8nMock``.

Nothing inside Hotline is faked: the only override is the backend's HTTP client. Each
test takes ``engine``, so it runs on the memory engine and, with a Redis at hand, on
Redis too. What the mock saw is read inside ``serving``: leaving it releases whatever
the mock still holds.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fastmcp_tasks.client import ToolTask, call_tool_task
from fastmcp_tasks.client_models import (
    CancelTaskRequest,
    CancelTaskRequestParams,
    ClientGetTaskResult,
    UpdateTaskRequest,
    UpdateTaskRequestParams,
)
from kubed.mcp import QuickMCP, ToolError
from kubed.mcp.protocol import types

from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery, TaskRecord, TaskState
from kubed.hotline.hub import Hub, Inboxes, TaskRecords, Turns
from kubed.hotline.main import create_app
from tests.fakes import CALLER, until
from tests.mock_backends import N8nMock, OpenAIMock, ReAsk, Seen
from tests.served import (
    AGENTS,
    ENDS,
    TOOL,
    config,
    n8n_config,
    posts,
    serving,
    stored,
)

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
    assert ttl == 7_200_000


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
            record = await stored(app, asked["task_id"])
            mailed = await (await app.resolve(TaskRecords)).outcomes(
                DEFAULT_TENANT, f"default/{CALLER}"
            )
        seen = posts(mock)
    # Review Focus 1: the answering call returned the end, so nothing is mailed.
    assert (record.told, mailed) == ("completed:2", [])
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


async def test_a_value_that_doesnt_fit_is_refused(engine) -> None:
    """MCP-35 at the MCP door: ``inputs`` is strict, as A2A's is, so a ``1`` is no
    approval. Refused, nothing is written or sent."""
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
                "inputs": {pending["input_id"]: 1},
            }
            with pytest.raises(ToolError):
                await client.call_tool("send_message", answer)
            record = await stored(app, asked["task_id"])
        seen = posts(mock)
    assert record.state == TaskState.INPUT_REQUIRED
    assert [m.role for m in record.messages].count("user") == 1
    assert len(seen) == 1


# cancel_task (MCP-8), listed to a client without MCP tasks (MCP-4).


async def test_cancel_task_cancels(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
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


# Path A parks at an input (MCP-15, MCP-35): one form elicitation keyed "inputs",
# answered with tasks/update, which re-runs the body from request_state.


@pytest.fixture
def queued(monkeypatch) -> list[tuple[str, int]]:
    """Every turn queued on Docket (path B); each goes on to the real method."""
    seen: list[tuple[str, int]] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        seen.append((task_id, number))
        return await real(self, tenant, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return seen


Handler = Callable[..., Awaitable[types.ElicitResult]]


def handler(
    answers: list[types.ElicitResult],
    then: types.ElicitResult | None = None,
) -> tuple[Handler, list[types.ElicitRequestFormParams]]:
    """A client's elicitation handler that gives ``answers`` in order, then
    ``then`` to every later ask, and the form params of every ask it was given."""
    asked: list[types.ElicitRequestFormParams] = []

    async def answer(
        message: str, response_type: Any, params: Any, context: Any
    ) -> types.ElicitResult:
        asked.append(params)
        if not answers and then is not None:
            return then
        return answers.pop(0)

    return answer, asked


def accept(**content: bool | str) -> types.ElicitResult:
    return types.ElicitResult(action="accept", content=content)


async def until_asked(task: ToolTask, *, besides: set[str] = frozenset()) -> Any:
    """The task's status once it waits on an input whose surfaced key is none of
    ``besides``: a later leg's ask, past an earlier one's."""
    found: list[ClientGetTaskResult] = []

    async def asked() -> bool:
        found[:] = [await task.status()]
        keys = set(found[0].input_requests or {})
        return found[0].status == "input_required" and not keys & besides

    await until(asked, timeout=ENDS)
    return found[0]


async def update(task: ToolTask, key: str, answer: dict[str, Any]) -> None:
    """``tasks/update`` with ``answer`` under the surfaced ``key``, as any tasks
    client sends it: FastMCP's own client checks a form's required keys first."""
    request = UpdateTaskRequest(
        params=UpdateTaskRequestParams(
            task_id=task.task_id, input_responses={key: answer}
        )
    )
    await task._client.session.send_request(request, types.Result)


def told(result: Any) -> list[str]:
    """The result's text lines after the view's JSON."""
    return [c.text for c in result.content[1:] if isinstance(c, types.TextContent)]


async def test_path_a_parks_with_one_form_and_resumes(engine, queued) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    ask, asked = handler([accept(**{"call-1": True, "call-2": False})])
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            status = await until_asked(task)
            result = await task.result()
            out = result.structured_content
            record = await stored(app, out["task_id"])
            mailed = await (await app.resolve(TaskRecords)).outcomes(
                DEFAULT_TENANT, f"default/{CALLER}"
            )
        sent_approvals = approvals(mock)
    # Review Focus 1 on path A: the resumed leg returned the end of the answer's
    # turn 2, so nothing is mailed.
    assert (record.told, mailed) == ("completed:2", [])
    [request] = status.input_requests.values()
    schema = request["params"]["requestedSchema"]
    assert request["method"] == "elicitation/create"
    assert set(schema["properties"]) == {"call-1", "call-2"}
    assert schema["properties"]["call-1"]["type"] == "boolean"
    assert schema["required"] == ["call-1", "call-2"]
    assert request["params"]["message"].startswith("assistant asks: assistant asks ")
    assert request["params"]["message"].endswith(f". (task {out['task_id']})")
    assert [form.message for form in asked] == [request["params"]["message"]]
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": False}),
    ]
    assert out["state"] == "completed" and queued == []
    assert record.caller == f"default/{CALLER}"  # Found 4, pinned
    # What the person answered, beside the agent's reply.
    assert told(result) == ["Answered: inputs={'call-1': true, 'call-2': false}."]


async def test_path_a_a_partial_form_parks_again(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            first = await until_asked(task)
            [key] = first.input_requests
            await update(task, key, {"action": "accept", "content": {"call-1": True}})
            second = await until_asked(task, besides={key})
            [again] = second.input_requests
            after_one = [r.path for r in approvals(mock)]
            await update(task, again, {"action": "accept", "content": {"call-2": True}})
            out = (await task.result()).structured_content
        sent_approvals = approvals(mock)
    [form] = second.input_requests.values()
    assert set(form["params"]["requestedSchema"]["properties"]) == {"call-2"}
    assert after_one == ["/agent-webhook/assistant/approvals/run-1/call-1"]
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": True}),
    ]
    assert out["state"] == "completed"


async def test_path_a_decline_rejects_every_approval(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    ask, asked = handler([types.ElicitResult(action="decline")])
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            result = await task.result()
        sent_approvals = approvals(mock)
    assert len(asked) == 1
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": False}),
        ("call-2", {"approved": False}),
    ]
    assert result.structured_content["state"] == "completed"
    assert told(result) == ["Answered: inputs={'call-1': false, 'call-2': false}."]


async def test_path_a_cancel_dismisses_and_asks_again(engine) -> None:
    app, mock = create_app(n8n_config(engine)), N8nMock()
    ask, asked = handler(
        [
            types.ElicitResult(action="cancel"),
            accept(**{"call-1": True, "call-2": True}),
        ]
    )
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            out = (await task.result()).structured_content
        sent_approvals = approvals(mock)
    assert [set(form.requested_schema["properties"]) for form in asked] == [
        {"call-1", "call-2"}
    ] * 2
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": True}),
    ]
    assert out["state"] == "completed"


async def test_path_a_answers_a_later_ask_with_the_same_id(engine) -> None:
    """I1: an agent that asks ``call-1`` again at turn 2 gets the second answer
    sent, not the first one's turn found again. Unanswered, every later form is
    dismissed until the input timeout fails the task."""
    app, mock = create_app(n8n_config(engine, input_timeout=3)), ReAsk()
    ask, asked = handler(
        [accept(**{"call-1": True}), accept(**{"call-1": False})],
        then=types.ElicitResult(action="cancel"),
    )
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            result = await task.result()
        sent_approvals = approvals(mock)
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-1", {"approved": False}),
    ]
    assert len(asked) == 2
    assert result.structured_content["state"] == "completed"
    # Only what the resumed turn answered, never a merge across turns.
    assert told(result) == ["Answered: inputs={'call-1': false}."]


async def test_a_second_update_sends_nothing(engine) -> None:
    """Review Focus 1: the same answer sent again finds nothing to answer."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    answer = {"action": "accept", "content": {"call-1": True, "call-2": True}}
    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            [key] = (await until_asked(task)).input_requests
            await update(task, key, answer)
            out = (await task.result()).structured_content
            await update(task, key, answer)
            record = await stored(app, out["task_id"])
        sent_approvals = approvals(mock)
    assert out["state"] == "completed"
    assert len(sent_approvals) == 2
    assert [m.role for m in record.messages].count("user") == 2


class Held:
    """``Hub.run_turn`` held once, on its first call for turn 2: a resumed leg that
    has accepted its answer and not yet claimed the turn."""

    def __init__(self) -> None:
        self.held = asyncio.Event()
        self.release = asyncio.Event()


@pytest.fixture
def held_turn(monkeypatch) -> Held:
    hold = Held()
    real = Hub.run_turn

    async def run_turn(
        self: Hub, tenant: str, task_id: str, number: int, **kwargs: Any
    ) -> TaskRecord:
        if number == 2 and not hold.held.is_set():
            hold.held.set()
            await hold.release.wait()
        return await real(self, tenant, task_id, number, **kwargs)

    monkeypatch.setattr(Hub, "run_turn", run_turn)
    return hold


async def redeliver(
    app: QuickMCP, task: ToolTask, carried: tuple[str | None, str | None] | None = None
) -> Any:
    """The MCP task's current leg run again under a fresh leg key, as Docket
    redelivers one: with the request state and answers stored now, or ``carried``
    (the raw pair a leg held earlier) written back first. Its result."""
    from datetime import timedelta

    from fastmcp_tasks.creation import enqueue_task_leg, registered_component_for_key
    from fastmcp_tasks.input_store import (
        _input_responses_key,
        _request_state_key,
        load_current_leg,
        load_task_args,
    )
    from fastmcp_tasks.keys import base_task_key, leg_execution_key, parse_task_key
    from kubed.mcp.tasks import Docket

    docket = await app.resolve(Docket)
    if carried is not None:
        state, responses = carried
        async with docket.redis() as redis:
            await redis.set(_request_state_key(docket, None, task.task_id), state)
            await redis.set(_input_responses_key(docket, None, task.task_id), responses)
    leg, number = await load_current_leg(docket, None, task.task_id)
    base = base_task_key(leg)
    component = await registered_component_for_key(
        app.server, parse_task_key(base)["component_identifier"]
    )
    arguments = await load_task_args(docket, None, task.task_id)
    again = leg_execution_key(base, number + 1)
    await enqueue_task_leg(app.server, docket, component, arguments, again)
    execution = await docket.get_execution(again)
    return await execution.get_result(timeout=timedelta(seconds=ENDS))


async def carried_now(app: QuickMCP, task: ToolTask) -> tuple[str | None, str | None]:
    """The raw request state and answers the MCP task's next leg would load."""
    from fastmcp_tasks.input_store import _input_responses_key, _request_state_key
    from kubed.mcp.tasks import Docket

    docket = await app.resolve(Docket)
    async with docket.redis() as redis:
        state = await redis.get(_request_state_key(docket, None, task.task_id))
        responses = await redis.get(_input_responses_key(docket, None, task.task_id))
    return state, responses


async def test_a_redelivered_leg_finds_its_own_answer(engine, held_turn) -> None:
    """Review Focus 1, I2: a resumed leg redelivered between accepting its answer
    and claiming the turn finds its own answer under its answer id and runs the
    turn. The first leg, let go after, finds the turn done: one POST per approval."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    answer = {"action": "accept", "content": {"call-1": True, "call-2": True}}
    async with serving(app, mock) as served, served.mcp() as client:
        try:
            async with asyncio.timeout(ENDS):
                task = await call_tool_task(
                    client,
                    "send_message",
                    {"to": "assistant", "message": "send an email"},
                )
                [key] = (await until_asked(task)).input_requests
                await update(task, key, answer)
                await held_turn.held.wait()
                [accepted] = await _tasks(app)
                redelivered = await redeliver(app, task)
                held_turn.release.set()
                out = (await task.result()).structured_content
                record = await stored(app, out["task_id"])
        finally:
            held_turn.release.set()
        sent_approvals = approvals(mock)
    assert (accepted.state, accepted.turn, accepted.runner_key) == (
        TaskState.WORKING,
        1,
        None,
    )
    assert redelivered.structured_content["state"] == "completed"
    assert out == redelivered.structured_content
    assert len(sent_approvals) == 2
    assert [m.role for m in record.messages].count("user") == 2


async def test_a_stale_leg_answers_nothing_at_a_later_ask(engine, held_turn) -> None:
    """A leg answered at turn 1, redelivered once the task asked the same id again
    at turn 2, sends nothing: the task still waits at turn 2."""
    app, mock = create_app(n8n_config(engine)), ReAsk()
    async with serving(app, mock) as served, served.mcp() as client:
        try:
            async with asyncio.timeout(ENDS):
                task = await call_tool_task(
                    client,
                    "send_message",
                    {"to": "assistant", "message": "send an email"},
                )
                [key] = (await until_asked(task)).input_requests
                await update(
                    task, key, {"action": "accept", "content": {"call-1": True}}
                )
                await held_turn.held.wait()
                stale = await carried_now(app, task)
                held_turn.release.set()
                await until_asked(task, besides={key})
                await redeliver(app, task, stale)
                [record] = await _tasks(app)
        finally:
            held_turn.release.set()
        sent_approvals = approvals(mock)
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
    ]
    assert (record.state, record.turn) == (TaskState.INPUT_REQUIRED, 2)
    assert [p.input_id for p in record.pending_inputs] == ["call-1"]
    assert [m.role for m in record.messages].count("user") == 2


async def test_an_answer_by_send_message_wins_over_the_park(engine) -> None:
    """Review Focus 2: answered by name while parked, the later tasks/update leg
    finds nothing pending, and returns the task as it is."""
    app, mock = create_app(n8n_config(engine)), N8nMock()
    ask, _ = handler([accept(**{"call-1": False, "call-2": False})])
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            await until_asked(task)
            [record] = [r for r in await _tasks(app) if r.agent == "default/assistant"]
            answer = {
                "to": "assistant",
                "task_id": record.task_id,
                "inputs": {"call-1": True, "call-2": True},
            }
            done = (await plain.call_tool("send_message", answer)).structured_content
            result = await task.result()
        sent_approvals = approvals(mock)
    assert done["state"] == "completed"
    assert result.structured_content == done
    assert [(r.path.rsplit("/", 1)[1], r.json) for r in sent_approvals] == [
        ("call-1", {"approved": True}),
        ("call-2", {"approved": True}),
    ]
    assert told(result) == ["Answered: inputs={'call-1': true, 'call-2': true}."]


async def test_an_unanswered_input_fails_on_path_a(engine) -> None:
    app, mock = create_app(n8n_config(engine, input_timeout=1)), N8nMock()
    ask, asked = handler([accept(**{"call-1": True, "call-2": True})])
    async with (
        serving(app, mock) as served,
        served.mcp(elicitation_handler=ask) as client,
    ):
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "send an email"}
            )
            await until_asked(task)
            [record] = await _tasks(app)
            failed = await settles(app, record.task_id, TaskState.FAILED)
            result = await task.result()
        sent_approvals = approvals(mock)
    out = result.structured_content
    assert len(asked) == 1
    assert (out["state"], out["status_message"], out["pending_inputs"]) == (
        "failed",
        "no answer to its input in time; send again",
        [],
    )
    assert failed.state == TaskState.FAILED
    assert sent_approvals == []
    assert told(result) == []


async def _tasks(app: QuickMCP, agent: str = "assistant") -> list[TaskRecord]:
    """The test client's tasks with ``agent``, newest first."""
    from kubed.hotline.domain import DEFAULT_TENANT, TaskQuery
    from kubed.hotline.hub import Hub

    hub = await app.resolve(Hub)
    page = await hub.list_tasks(
        DEFAULT_TENANT, f"default/{CALLER}", TaskQuery(agent=agent)
    )
    return page.tasks


# tasks/cancel (MCP-17, STA-13). A task parked at an input is only dismissed (Dr K,
# 2026-12-10: headless Claude Code cancels a task that asks, and tasks/cancel says
# no why): it keeps waiting, and an answer, cancel_task or the input timeout ends
# it. A task that moved on since it parked, and mail, are cancelled.


async def cancel(client: Any, task_id: str) -> None:
    """``tasks/cancel`` of the MCP task ``task_id``, from ``client``: any tasks
    client may send it, not only the one that made the task."""
    request = CancelTaskRequest(params=CancelTaskRequestParams(task_id=task_id))
    await client.session.send_request(request, types.Result)


async def parked_deploy(app: QuickMCP, client: Any) -> tuple[ToolTask, TaskRecord]:
    """``deployer``'s send, as an MCP task parked at its approval."""
    task = await call_tool_task(
        client, "send_message", {"to": "deployer", "message": "deploy"}
    )
    await until_asked(task)
    [record] = await _tasks(app, "deployer")
    return task, record


def held_answer(record: TaskRecord) -> dict[str, Any]:
    """``record``'s approval answered by name, its turn held by the mock until its
    ``gate`` is set."""
    [pending] = record.pending_inputs
    return {
        "to": "deployer",
        "task_id": record.task_id,
        "inputs": {pending.input_id: True},
        "message": "gated",
        "wait_seconds": 0,
    }


async def test_tasks_cancel_dismisses_a_parked_task(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            task, parked = await parked_deploy(app, client)
            await task.cancel()
            status = await task.status()
            kept = await stored(app, parked.task_id)
            # As a headless caller would: read the task, then answer it by name.
            [pending] = kept.pending_inputs
            answer = {
                "to": "deployer",
                "task_id": parked.task_id,
                "inputs": {pending.input_id: True},
            }
            done = (await plain.call_tool("send_message", answer)).structured_content
        seen = posts(mock)
    assert status.status == "cancelled"
    assert (kept.state, kept.pending_inputs, kept.status_message) == (
        TaskState.INPUT_REQUIRED,
        parked.pending_inputs,
        parked.status_message,
    )
    assert (done["state"], done["message"]) == ("completed", "deployed")
    assert len(seen) == 2


async def test_tasks_cancel_cancels_a_task_answered_since_it_parked(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            task, parked = await parked_deploy(app, client)
            answered = await plain.call_tool("send_message", held_answer(parked))
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            await task.cancel()
            record = await settles(app, parked.task_id, TaskState.CANCELLED)
        seen = posts(mock)
    assert answered.structured_content["state"] == "working"
    assert (record.status_message, record.pending_inputs) == (
        "cancelled by the caller",
        [],
    )
    assert len(seen) == 2


async def test_tasks_cancel_of_another_tenant_changes_nothing(engine) -> None:
    """Review Focus 3: another tenant's tasks/cancel finds no park, and an MCP task
    Hotline never parked has none."""
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp({"Hotline-Tenant": "other"}) as other,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            task, parked = await parked_deploy(app, client)
            await plain.call_tool("send_message", held_answer(parked))
            await until(lambda: mock.waiting == 1, timeout=ENDS)
            await cancel(other, task.task_id)
            working = await stored(app, parked.task_id)
            mock.gate.set()
            done = await settles(app, parked.task_id, TaskState.COMPLETED)
            plain_task = await call_tool_task(
                client, "send_message", {"to": "assistant", "message": "hi"}
            )
            out = (await plain_task.result()).structured_content
            await cancel(client, plain_task.task_id)
            unparked = await stored(app, out["task_id"])
    assert working.state == TaskState.WORKING
    assert done.messages[-1].parts[0].text == "deployed"
    assert unparked.state == TaskState.COMPLETED


async def test_tasks_cancel_cancels_mail_on_path_a(engine) -> None:
    """MAIL-23: a path A send to an inbox, cancelled while it waits, cancels the mail
    task; ``next`` then skips its message (MAIL-28)."""
    from kubed.hotline.domain import DEFAULT_TENANT
    from kubed.hotline.hub import Inboxes, Mail

    app = create_app({**config(engine), "mail": {"answer_timeout": 30}})
    async with serving(app, OpenAIMock()) as served, served.mcp() as client:
        await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "default/helper")
        mail = await app.resolve(Mail)
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(
                client,
                "send_message",
                {"to": "helper", "message": "ping", "wait_seconds": 30},
            )

            async def posted() -> bool:
                return await mail.waiting(DEFAULT_TENANT, "default/helper") > 0

            await until(posted, timeout=ENDS)
            [sent] = await _tasks(app, "helper")
            await task.cancel()
            record = await settles(app, sent.task_id, TaskState.CANCELLED)
            taken = await mail.next(DEFAULT_TENANT, "default/helper")
    assert record.status_message == "cancelled by the caller"
    assert taken == (None, 0)


# A path A send that waits in its conversation's queue (MCP-12, STA-18).


async def held_head(client: Any, mock: OpenAIMock) -> dict[str, Any]:
    """A path B send held running at the mock: its conversation's head."""
    sent = await client.call_tool(
        "send_message", {"to": "assistant", "message": "gated", "wait_seconds": 0}
    )
    await until(lambda: mock.waiting == 1, timeout=ENDS)
    return sent.structured_content


def behind(head: dict[str, Any], wait: float) -> dict[str, Any]:
    return {
        "to": "assistant",
        "message": "next",
        "context_id": head["context_id"],
        "wait_seconds": wait,
    }


async def second(app: QuickMCP, head_id: str) -> TaskRecord:
    """The caller's task other than the head, once it waits behind it."""
    hub = await app.resolve(Hub)
    found: list[TaskRecord] = []

    async def waits() -> bool:
        page = await hub.list_tasks(
            DEFAULT_TENANT, f"default/{CALLER}", TaskQuery(agent="assistant")
        )
        found[:] = [t for t in page.tasks if t.task_id != head_id]
        return bool(found) and found[0].status_message is not None

    await until(waits, timeout=ENDS)
    return found[0]


async def still_waits(task: ToolTask) -> None:
    """The MCP task's execution is still waiting on its Hotline task: given a tenth
    of a second, one that returned at once would read ``completed``."""
    await asyncio.sleep(0.1)
    assert (await task.status()).status == "working"


@pytest.fixture
def enqueued(monkeypatch) -> list[str]:
    """The task of every turn queued on Docket; each goes on to the real method."""
    seen: list[str] = []
    real = Turns.enqueue

    async def enqueue(self: Turns, tenant: str, task_id: str, number: int) -> str:
        seen.append(task_id)
        return await real(self, tenant, task_id, number)

    monkeypatch.setattr(Turns, "enqueue", enqueue)
    return seen


async def test_a_waiting_mcp_task_runs_on_docket_and_holds_until_it_ends(
    engine, enqueued
) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            head = await held_head(plain, mock)
            task = await call_tool_task(client, "send_message", behind(head, 0))
            await still_waits(task)
            mock.gate.set()
            out = (await task.result()).structured_content
            done = await stored(app, out["task_id"])
    assert out["state"] == "completed"
    assert done.messages[-1].parts[0].text == "turn 2"
    assert out["task_id"] in enqueued, "its turn is Docket work"


async def test_a_waiting_mcp_task_that_settles_is_returned_whole(
    engine,
) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            head = await held_head(plain, mock)
            task = await call_tool_task(client, "send_message", behind(head, ENDS))
            await second(app, head["task_id"])
            await still_waits(task)
            mock.gate.set()
            out = (await task.result()).structured_content
    assert (out["state"], out["message"]) == ("completed", "turn 2")


async def test_cancelling_a_waiting_mcp_task_leaves_the_head_alone(engine) -> None:
    app, mock = create_app(config(engine)), OpenAIMock()
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        async with asyncio.timeout(ENDS):
            head = await held_head(plain, mock)
            task = await call_tool_task(client, "send_message", behind(head, ENDS))
            waiting = await second(app, head["task_id"])
            await still_waits(task)
            await task.cancel()
            cancelled = await settles(app, waiting.task_id, TaskState.CANCELLED)
            held = mock.waiting
            mock.gate.set()
            await settles(app, head["task_id"], TaskState.COMPLETED)
        seen = posts(mock)
    assert cancelled.status_message == "cancelled by the caller"
    assert held == 1, "the head still runs"
    assert [p.json["input"] for p in seen] == ["gated"]


# A path A send whose turn goes to the background (MCP-12, BCK-32, STA-19).

# ``deployer`` in the background: it asks its approval at once, and the answer's
# turn is the background job.
NIGHTLY = {
    "name": "nightly",
    "description": "Deploys in the background, once a deploy is approved.",
    "backend": "openai",
    "model": "gpt-5",
    "body": {"tools": [TOOL], "background": True},
}


@pytest.mark.parametrize(
    ("to", "message", "job"),
    [
        pytest.param("worker", "work", "resp_1", id="a-first-send"),
        pytest.param("nightly", "deploy", "resp_2", id="a-resumed-leg"),
    ],
)
async def test_a_background_job_on_path_a_holds_until_it_completes(
    engine, fast_checks, to: str, message: str, job: str
) -> None:
    """The execution holds on a pending task past ``wait_seconds`` and holds no
    worker: it returns the completed task once the job finishes (MCP-12, STA-19).
    A resumed leg (``nightly``'s approval answered) holds the same way."""
    app = create_app({**config(engine), "agents": [*AGENTS, NIGHTLY]})
    mock = OpenAIMock()
    sent = {"to": to, "message": message, "wait_seconds": 0}

    def checked() -> bool:
        return any(r.method == "GET" and r.path.endswith(job) for r in mock.requests)

    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(client, "send_message", sent)
            if to == "nightly":
                [key] = (await until_asked(task)).input_requests
                await update(
                    task, key, {"action": "accept", "content": {"mcpr_1": True}}
                )
            # Checked, so pending and unfinished: only now does it finish.
            await until(checked, timeout=ENDS)
            await still_waits(task)
            mock.finish(job)
            out = (await task.result()).structured_content
            cancelled = list(mock.cancelled)
    assert (out["state"], out["message"]) == ("completed", "done")
    assert cancelled == []


async def test_cancelling_a_held_background_job_cancels_once(
    engine, fast_checks
) -> None:
    """``tasks/cancel`` of a pending job's hold cancels the task, and the backend is
    told to cancel the job once, by its ``unjob:`` (BCK-16, STA-19)."""
    app, mock = create_app(config(engine)), OpenAIMock()
    sent = {"to": "worker", "message": "work", "wait_seconds": 0}

    def checked() -> bool:
        return any(
            r.method == "GET" and r.path.endswith("resp_1") for r in mock.requests
        )

    async with serving(app, mock) as served, served.mcp() as client:
        async with asyncio.timeout(ENDS):
            task = await call_tool_task(client, "send_message", sent)
            await until(checked, timeout=ENDS)
            await still_waits(task)
            await task.cancel()

            async def cancelled() -> bool:
                return list(mock.cancelled) == ["resp_1"]

            await until(cancelled, timeout=ENDS)
            [hotline] = (
                await (await app.resolve(Hub)).list_tasks(
                    DEFAULT_TENANT, f"default/{CALLER}", TaskQuery(agent="worker")
                )
            ).tasks
            ended = await settles(app, hotline.task_id, TaskState.CANCELLED)
            await asyncio.sleep(0.2)  # a second cancel would land by now
            told = list(mock.cancelled)
    assert ended.state == TaskState.CANCELLED
    assert told == ["resp_1"]


# The cap on running turns and the task workers (CFG-5, CFG-6, STA-12, MCP-44).


async def test_twenty_held_sends_leave_room_for_a_turn(engine) -> None:
    """Twenty path A sends held on mail keep twenty workers; the default workers
    leave room for another send's turn (MCP-44)."""
    app, mock = create_app(config(engine)), OpenAIMock()
    sent = {"to": "docs", "message": "ping", "wait_seconds": 0}
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "default/docs")
        hub = await app.resolve(Hub)
        async with asyncio.timeout(ENDS):
            held = [
                await call_tool_task(client, "send_message", sent) for _ in range(20)
            ]

            async def all_sent() -> bool:
                page = await hub.list_tasks(
                    DEFAULT_TENANT, f"default/{CALLER}", TaskQuery(agent="docs")
                )
                return len(page.tasks) == 20

            await until(all_sent, timeout=ENDS)
            before = [(await task.status()).status for task in held]
            # A real-time contract: the send completes within 5 s of the holds.
            async with asyncio.timeout(5):
                out = (
                    await plain.call_tool(
                        "send_message", {"to": "assistant", "message": "hi"}
                    )
                ).structured_content
            states = [(await task.status()).status for task in held]
            for task in held:
                await task.cancel()
    assert out["state"] == "completed"
    assert before == ["working"] * 20
    assert states == ["working"] * 20


async def test_a_stop_ends_twenty_held_sends_and_a_turn_on_the_cap(engine) -> None:
    """A stop ends every held send and a turn waiting for a place within its bound
    (MCP-44, STA-14): kubed-mcp's drain waits for each execution, and the bus closes
    only after it, so a hold that waited on the bus alone kept the stop waiting."""
    app, mock = create_app(config(engine, max_running_turns=1)), OpenAIMock()
    sent = {"to": "docs", "message": "ping", "wait_seconds": 0}
    async with (
        serving(app, mock) as served,
        served.mcp() as client,
        served.mcp(mode="legacy") as plain,
    ):
        await (await app.resolve(Inboxes)).touch(DEFAULT_TENANT, "default/docs")
        hub = await app.resolve(Hub)
        async with asyncio.timeout(ENDS):
            await held_head(plain, mock)
            on_cap = {"to": "assistant", "message": "other", "wait_seconds": 0}
            await plain.call_tool("send_message", on_cap)
            held = [
                await call_tool_task(client, "send_message", sent) for _ in range(20)
            ]

            async def all_sent() -> bool:
                page = await hub.list_tasks(
                    DEFAULT_TENANT, f"default/{CALLER}", TaskQuery(agent="docs")
                )
                return len(page.tasks) == 20

            await until(all_sent, timeout=ENDS)
            states = [(await task.status()).status for task in held]
            sent_on = len(posts(mock))
    # Leaving ``serving`` is the stop: a hold it left waiting fails it with
    # TimeoutError.
    assert (states, sent_on) == (["working"] * 20, 1)


async def test_a_turn_past_the_cap_waits_for_a_place(engine) -> None:
    """With one place, a second turn's send waits for the first's: its request
    reaches the backend only once the first has returned (CFG-6)."""
    app, mock = create_app(config(engine, max_running_turns=1)), OpenAIMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            first = await held_head(client, mock)
            other = await client.call_tool(
                "send_message",
                {"to": "assistant", "message": "other", "wait_seconds": 0},
            )
            # A real-time contract: a turn that took no place would have posted by now.
            await asyncio.sleep(0.3)
            before = len(posts(mock))
            mock.gate.set()
            ids = [first["task_id"], other.structured_content["task_id"]]
            for task_id in ids:
                await settles(app, task_id, TaskState.COMPLETED)
            after = len(posts(mock))
    assert (before, after) == (1, 2)
