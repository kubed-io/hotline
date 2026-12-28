"""An `a2a` turn answered with a `Task`: each remote state as Hotline's (BCK-26)."""

from __future__ import annotations

from typing import Any

import pytest

from kubed.hotline.backends import TurnResult
from kubed.hotline.domain import Artifact, PendingInput, TaskState, TextPart
from tests.mock_a2a import FOO, KAGENT, A2AMock, backend_on, resolved
from tests.mock_backends import FakeTask, text

pytestmark = pytest.mark.unit


def task(state: str, words: str | None = None, **more: Any) -> dict[str, Any]:
    """A JSON-RPC answer whose result is the remote task ``rt-1`` in ``state``,
    its status message saying ``words`` when given."""
    status: dict[str, Any] = {"state": f"TASK_STATE_{state}"}
    if words is not None:
        status["message"] = {
            "messageId": "m-1",
            "role": "ROLE_AGENT",
            "parts": [{"text": words}],
        }
    return {
        "result": {
            "task": {"id": "rt-1", "contextId": "rc-1", "status": status, **more}
        }
    }


async def sent(
    answer: dict[str, Any], prior: dict[str, Any] | None = None
) -> tuple[TurnResult, A2AMock]:
    """One send whose answer is ``answer``, and the mock that saw it."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [answer]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.send(agent, FakeTask(backend_state=prior or {}), "hi")
    return result, mock


async def test_a_completed_task_gives_its_status_message_and_artifacts() -> None:
    artifact = {
        "artifactId": "a-1",
        "name": "report",
        "parts": [{"text": "all green"}, {"url": "https://x.example/f.pdf"}],
        "metadata": {"pods": 3},
    }
    result, _ = await sent(task("COMPLETED", "done", artifacts=[artifact]))
    assert (result.state, text(result)) == (TaskState.COMPLETED, "done")
    assert result.artifacts == [
        Artifact(
            artifact_id="a-1",
            name="report",
            parts=[TextPart(text="all green")],
            metadata={"pods": 3},
        )
    ], "a file part is left out"
    assert result.cursor == "rc-1"
    assert result.backend_state == {
        "cursor": "rc-1",
        "task_id": "rt-1",
        "remote_state": "TASK_STATE_COMPLETED",
    }


@pytest.mark.parametrize(
    ("state", "words", "status"),
    [
        ("FAILED", "out of memory", "out of memory"),
        ("FAILED", None, "the agent's task failed"),
        ("REJECTED", "not my job", "not my job"),
        ("REJECTED", None, "the agent rejected the message"),
        (
            "AUTH_REQUIRED",
            "sign in at …",
            "the agent asked for an authorization Hotline can't give",
        ),
    ],
)
async def test_a_task_that_ends_badly_fails_the_turn(
    state: str, words: str | None, status: str
) -> None:
    """REJECTED is failed, never Hotline's own rejected (MAIL-35)."""
    result, mock = await sent(task(state, words), prior={"cursor": "rc-0"})
    assert (result.state, result.status_message) == (TaskState.FAILED, status)
    assert result.backend_state["remote_state"] == f"TASK_STATE_{state}"
    assert result.cursor == "rc-1"
    assert [s.method for s in mock.seen] == ["SendMessage"], "no cancel of its own"


async def test_a_canceled_task_is_cancelled() -> None:
    result, _ = await sent(task("CANCELED"))
    assert result.state is TaskState.CANCELLED


@pytest.mark.parametrize("state", ["WORKING", "SUBMITTED"])
async def test_a_running_task_is_pending_on_its_id(state: str) -> None:
    result, mock = await sent(task(state, "on it"))
    assert (result.state, result.job) == (TaskState.WORKING, "rt-1")
    assert result.backend_state["task_id"] == "rt-1"
    assert len(mock.seen) == 1, "nothing follows it in the turn"


@pytest.mark.parametrize(
    ("words", "prompt"),
    [("which namespace?", "which namespace?"), (None, "the agent asks for more input")],
)
async def test_input_required_is_one_open_question(
    words: str | None, prompt: str
) -> None:
    result, _ = await sent(task("INPUT_REQUIRED", words))
    assert result.state is TaskState.INPUT_REQUIRED
    assert result.pending_inputs == [
        PendingInput(input_id="reply", kind="question", prompt=prompt)
    ]
    assert text(result) == words


async def test_after_a_terminal_task_the_next_turn_sends_no_task_id() -> None:
    """Review Focus 3: the context goes on, the ended task is not named."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("COMPLETED", "one"), task("COMPLETED", "two")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        first = await backend.send(agent, FakeTask(), "one")
        await backend.send(agent, FakeTask(backend_state=first.backend_state), "two")
    message = mock.seen[1].params["message"]
    assert message["contextId"] == "rc-1" and "taskId" not in message
