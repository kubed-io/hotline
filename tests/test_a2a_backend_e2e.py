"""The `a2a` backend end to end: the real composition, its lifespan and Docket
worker, and the real backend speaking to ``A2AMock``. Nothing inside Hotline is
faked."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastmcp import Client
from kubed.mcp import QuickMCP

from kubed.hotline.backends.outbound import StrangerClient
from kubed.hotline.domain import TaskState
from kubed.hotline.main import build, create_app
from tests.fakes import load_file, until
from tests.mock_a2a import (
    ELSEWHERE,
    FOO,
    HITL_CARD,
    HITL_URI,
    KAGENT,
    A2AMock,
    bare,
    card_on,
    http,
    paused,
    task,
)
from tests.served import ENDS, config, serving, stored
from tests.stranger import guard

pytestmark = pytest.mark.unit


def kagent(store: dict[str, Any]) -> dict[str, Any]:
    """An app's config whose one agent is ``kagent/foo`` on the ``a2a`` backend."""
    return {**config(store), "backends": [KAGENT], "agents": [FOO]}


async def send(client: Client, wait: float = ENDS, **more: Any) -> dict[str, Any]:
    """``send_message`` to ``kagent/foo`` on path B, waiting ``wait`` seconds."""
    arguments = {"to": "kagent/foo", "message": "check the pods", "wait_seconds": wait}
    return (
        await client.call_tool("send_message", {**arguments, **more})
    ).structured_content


async def sent(
    store: dict[str, Any], mock: A2AMock, app: QuickMCP | None = None
) -> dict[str, Any]:
    """One path B ``send_message`` to ``kagent/foo``, served until every turn has
    drained: its view."""
    app = app or create_app(kagent(store))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            view = await send(client)
    return view


async def test_send_message_reaches_the_remote_and_returns_its_answer(engine) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("COMPLETED", "the pods are fine")]
    view = await sent(engine, mock)
    assert (view["state"], view["message"]) == ("completed", "the pods are fine")
    (seen,) = mock.seen
    assert seen.params["message"]["parts"] == [{"text": "check the pods"}]


async def test_a_working_remote_task_is_finished_by_a_check(
    engine, fast_checks
) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("WORKING")]
    mock.answers["GetTask"] = [bare("COMPLETED", "done")]
    view = await sent(engine, mock)
    assert (view["state"], view["message"]) == ("completed", "done")
    assert [(s.method, s.params.get("id")) for s in mock.seen] == [
        ("SendMessage", None),
        ("GetTask", "rt-1"),
    ]


async def test_an_input_required_remote_task_is_answered_through_send_message(
    engine,
) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [
        task("INPUT_REQUIRED", "which namespace?"),
        task("COMPLETED", "checked kube-system"),
    ]
    app = create_app(kagent(engine))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            asked = await send(client)
            done = await send(client, message="kube-system", task_id=asked["task_id"])
    assert asked["state"] == "input_required"
    assert (done["state"], done["message"]) == ("completed", "checked kube-system")
    message = mock.seen[1].params["message"]
    assert (message["parts"], message["taskId"]) == ([{"text": "kube-system"}], "rt-1")


async def test_cancel_task_reaches_the_remote_as_cancel_task(
    engine, slow_checks
) -> None:
    """A pending task's one backend cancel is its unjob: timer's (BCK-16)."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("WORKING")]
    mock.answers["CancelTask"] = [bare("CANCELED")]
    app = create_app(kagent(engine))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            task_id = (await send(client, wait=0))["task_id"]

            async def pending() -> bool:
                return (await stored(app, task_id)).job == "rt-1"

            await until(pending, timeout=ENDS)
            await client.call_tool("cancel_task", {"task_id": task_id})
            await until(lambda: len(mock.seen) == 2, timeout=ENDS)
            record = await stored(app, task_id)
    assert record.state == TaskState.CANCELLED
    assert [(s.method, s.params.get("id")) for s in mock.seen] == [
        ("SendMessage", None),
        ("CancelTask", "rt-1"),
    ]


async def test_an_interface_on_another_origin_is_reached_without_credentials(
    engine,
) -> None:
    mock = A2AMock(card_on(f"https://{ELSEWHERE}/a2a"))
    strangers, _, network = guard(
        {ELSEWHERE: [["8.8.8.8"]]}, http(task("COMPLETED", "far away"))
    )
    app = create_app(kagent(engine))
    app.override(StrangerClient, strangers)
    view = await sent(engine, mock, app)
    assert (view["state"], view["message"]) == ("completed", "far away")
    (stream,) = network.streams
    assert b"kagent-token" not in stream.written and b"x-user-id" not in stream.written
    assert (mock.card_reads, mock.seen) == (1, []), "only the card went to card_url"


async def test_a_missing_header_reference_fails_with_no_credential(
    engine, tmp_path
) -> None:
    """CFG-23: the turn fails, nothing is sent, and the agent stays online."""
    entry = {**KAGENT, "headers": {"x-user-id": "env://USER_ID"}}
    text = json.dumps({**kagent(engine), "backends": [entry]})
    app, mock = build(load_file(tmp_path, text)), A2AMock()
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            view = await send(client)
            listed = (await served.http.get("/agents")).json()["agents"]
    assert (view["state"], view["status_message"]) == (
        "failed",
        "the agent's backend has no credential",
    )
    assert (mock.card_reads, mock.seen) == (0, [])
    assert {a["name"]: a["status"] for a in listed}["foo"] == "online"


async def test_after_auth_required_the_remote_gets_one_cancel_from_the_hub(
    engine,
) -> None:
    """The remote task is still open, and the backend sends no cancel of its own:
    the hub's cancel after the failed turn is the one (BCK-16, BCK-26)."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("AUTH_REQUIRED")]
    mock.answers["CancelTask"] = [bare("CANCELED")]
    view = await sent(engine, mock)
    assert view["state"] == TaskState.FAILED
    assert [(s.method, s.params.get("id")) for s in mock.seen] == [
        ("SendMessage", None),
        ("CancelTask", "rt-1"),
    ]


async def test_after_a_remote_failed_it_gets_none(engine) -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("FAILED", "out of memory")]
    view = await sent(engine, mock)
    assert view["state"] == TaskState.FAILED
    assert [s.method for s in mock.seen] == ["SendMessage"]


def approval(*tools: dict[str, Any], **more: Any) -> dict[str, Any]:
    """kagent's tool approval request (BCK-30)."""
    return {"type": "tool_approval_request", "tools": list(tools), **more}


async def test_an_mcp_caller_answers_a_kagent_approval(engine) -> None:
    """A partial answer sends nothing and leaves only the rest pending; the answer
    that completes the pause sends one response, the reason with the rejection."""
    mock = A2AMock(HITL_CARD)
    tools = approval(
        {"id": "call-1", "name": "delete"}, {"id": "call-2", "name": "get"}
    )
    mock.answers["SendMessage"] = [paused(tools), task("COMPLETED", "deleted")]
    app = create_app(kagent(engine))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            asked = await send(client)
            more = {"task_id": asked["task_id"]}
            half = await send(
                client, message="out of scope", inputs={"call-1": False}, **more
            )
            seen = len(mock.seen)
            done = await send(client, inputs={"call-2": True}, **more)
            listed = (await served.http.get("/agents")).json()["agents"]
    assert [p["input_id"] for p in asked["pending_inputs"]] == ["call-1", "call-2"]
    assert half["state"] == "input_required"
    assert [p["input_id"] for p in half["pending_inputs"]] == ["call-2"]
    assert seen == 1, "the partial answer sent nothing"
    assert (done["state"], done["message"]) == ("completed", "deleted")
    assert mock.seen[1].params["message"]["metadata"][HITL_URI]["approvals"] == [
        {"id": "call-1", "approved": False, "rejection_reason": "out of scope"},
        {"id": "call-2", "approved": True},
    ]
    (foo,) = [a for a in listed if a["name"] == "foo"]
    assert foo["capabilities"]["approvals"] is True


async def test_a_secret_in_args_is_redacted_from_prompt_and_metadata(engine) -> None:
    """BCK-15 over BCK-30's prompts and metadata, a long argument list's too."""
    short = {"id": "c-1", "name": "get", "args": {"token": "kagent-token"}}
    long_ = {"id": "c-2", "name": "put", "args": {"blob": "x" * 2100 + "kagent-token"}}
    nested = {"subagent_name": "kagent-token", "tools": [short, long_]}
    mock = A2AMock(HITL_CARD)
    mock.answers["SendMessage"] = [paused(approval(nested=nested))]
    app = create_app(kagent(engine))
    async with serving(app, mock) as served, served.mcp(mode="legacy") as client:
        async with asyncio.timeout(ENDS):
            view = await send(client)
            read = await client.read_resource(f"a2a://tasks/{view['task_id']}")
    assert [p["input_id"] for p in view["pending_inputs"]] == ["c-1", "c-2"]
    assert view["pending_inputs"][1]["prompt"].endswith(
        "asks to run the tool put; its arguments are in this input's metadata"
    )
    assert "kagent-token" not in json.dumps(view["pending_inputs"])
    assert "kagent-token" not in read[0].text
