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
from tests.mock_a2a import FOO, KAGENT, A2AMock
from tests.served import ENDS, config, serving, stored
from tests.stranger import guard
from tests.test_backend_a2a_send import ELSEWHERE, card_on, http
from tests.test_backend_a2a_tasks import task

pytestmark = pytest.mark.unit


def kagent(store: dict[str, Any]) -> dict[str, Any]:
    """An app's config whose one agent is ``kagent/foo`` on the ``a2a`` backend."""
    return {**config(store), "backends": [KAGENT], "agents": [FOO]}


def bare(state: str, words: str | None = None) -> dict[str, Any]:
    """A JSON-RPC answer whose result is the bare remote task rt-1, as GetTask and
    CancelTask answer one."""
    return {"result": task(state, words)["result"]["task"]}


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
    mock.answers["CancelTask"] = [{"result": task("CANCELED")["result"]["task"]}]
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
