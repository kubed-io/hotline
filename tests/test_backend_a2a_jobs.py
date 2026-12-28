"""An `a2a` agent's pending task: its checks (BCK-33) and its cancel (BCK-16)."""

from __future__ import annotations

from typing import Any

import anyio
import httpx2
import pytest

from kubed.hotline.backends import a2a as a2a_module
from kubed.hotline.backends.a2a import A2ABackend
from kubed.hotline.backends.outbound import StrangerClient
from kubed.hotline.domain import TaskState
from tests.mock_a2a import CARD, FOO, KAGENT, A2AMock, backend_on, resolved
from tests.mock_backends import FakeTask, text
from tests.test_backend_a2a_tasks import task as sent_task

pytestmark = pytest.mark.unit


def task(state: str, words: str | None = None) -> dict[str, Any]:
    """A JSON-RPC answer whose result is the bare remote task rt-1, as GetTask and
    CancelTask answer one."""
    return {"result": sent_task(state, words)["result"]["task"]}


def on(remote: str = "WORKING", **more: Any) -> FakeTask:
    """A task whose remote task rt-1 was last seen in ``remote``."""
    state = {
        "cursor": "rc-1",
        "task_id": "rt-1",
        "remote_state": f"TASK_STATE_{remote}",
    }
    return FakeTask(backend_state={**state, **more})


async def test_a_check_is_one_get_task_on_the_job() -> None:
    mock = A2AMock()
    mock.answers["GetTask"] = [task("COMPLETED", "done")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, on())
    assert [(s.method, s.params) for s in mock.seen] == [("GetTask", {"id": "rt-1"})]
    assert (result.state, text(result), result.job) == (
        TaskState.COMPLETED,
        "done",
        None,
    )


async def test_a_check_that_finds_it_working_stays_pending() -> None:
    mock = A2AMock()
    mock.answers["GetTask"] = [task("WORKING")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, on())
    assert (result.state, result.job) == (TaskState.WORKING, "rt-1")


@pytest.mark.parametrize(
    ("answer", "after"),
    [
        ((500, {"error": "down"}), None),
        ((503, ""), None),
        ((429, "", {"Retry-After": "7"}), 7.0),
    ],
    ids=["500", "503", "429"],
)
async def test_a_check_that_meets_a_busy_agent_stays_pending(
    answer: tuple[Any, ...], after: float | None
) -> None:
    mock = A2AMock()
    mock.answers["GetTask"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    pending = on()
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, pending)
    assert (result.state, result.job, result.check_after) == (
        TaskState.WORKING,
        "rt-1",
        after,
    )
    assert result.backend_state == pending.backend_state


async def test_a_check_that_cannot_reach_the_agent_stays_pending() -> None:
    agent = await resolved([KAGENT], [FOO])

    def card_only(request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            return httpx2.Response(200, json=CARD)
        raise httpx2.ConnectError("connection refused", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(card_only)) as client:
        backend = A2ABackend(client, StrangerClient())
        result = await backend.check(agent, on())
    assert (result.state, result.job) == (TaskState.WORKING, "rt-1")


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (
            {"error": {"code": -32001, "message": "secret detail"}},
            "the agent answered an error (-32001)",
        ),
        (
            task("AUTH_REQUIRED"),
            "the agent asked for an authorization Hotline can't give",
        ),
    ],
    ids=["rpc-error", "auth-required"],
)
async def test_a_check_that_finds_the_task_ended_badly_fails(
    answer: dict[str, Any], status: str
) -> None:
    mock = A2AMock()
    mock.answers["GetTask"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.check(agent, on())
    assert (result.state, result.status_message, result.job) == (
        TaskState.FAILED,
        status,
        None,
    )
    assert [s.method for s in mock.seen] == ["GetTask"], "no cancel of its own"


@pytest.mark.parametrize("remote", ["AUTH_REQUIRED", "INPUT_REQUIRED", "WORKING"])
async def test_cancel_sends_cancel_task_on_a_remote_task_still_open(
    remote: str,
) -> None:
    mock = A2AMock()
    mock.answers["CancelTask"] = [task("CANCELED")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
        await backend.cancel(agent, on(remote))
    assert [(s.method, s.params) for s in mock.seen] == [("CancelTask", {"id": "rt-1"})]


@pytest.mark.parametrize(
    "pending",
    [
        on("FAILED"),
        on("COMPLETED"),
        on("CANCELED"),
        on("REJECTED"),
        FakeTask(backend_state={"cursor": "rc-1"}),
    ],
    ids=["failed", "completed", "canceled", "rejected", "message"],
)
async def test_cancel_sends_nothing_once_nothing_runs(pending: FakeTask) -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
        await backend.cancel(agent, pending)
    assert mock.seen == []


async def test_cancel_sends_nothing_before_the_card_is_read() -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        await backend.cancel(agent, on())
    assert (mock.card_reads, mock.seen) == (0, [])


async def test_cancel_never_raises(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An error answer, a remote that hangs past CANCEL_TIMEOUT, and a header
    reference that found nothing: each is swallowed (BCK-16)."""
    monkeypatch.setattr(a2a_module, "CANCEL_TIMEOUT", 0.05)

    async def hang(params: dict[str, Any]) -> Any:
        await anyio.Event().wait()

    user = tmp_path / "user"
    user.write_text("hotline")
    mock = A2AMock()
    mock.answers["CancelTask"] = [{"error": {"code": -32001, "message": "no"}}, hang]
    entry = {**KAGENT, "headers": {"x-user-id": f"file://{user}"}}
    agent = await resolved([entry], [FOO], tmp_path=tmp_path)
    async with backend_on(mock.app) as backend:
        await backend.interface(agent)
        await backend.cancel(agent, on())
        began = anyio.current_time()
        await backend.cancel(agent, on())
        # The cancel is shielded, so no outer scope could cut it: its own bound did.
        assert anyio.current_time() - began < 1
        user.unlink()
        await backend.cancel(agent, on())
    assert [s.method for s in mock.seen] == ["CancelTask", "CancelTask"]
