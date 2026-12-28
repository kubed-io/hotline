"""An `a2a` answer to the remote's question (BCK-26), and who a request says sends
(BCK-38)."""

from __future__ import annotations

import json

import pytest

from kubed.hotline.backends import UnknownInputError
from kubed.hotline.domain import PendingInput, TaskState
from tests.mock_a2a import FOO, KAGENT, A2AMock, backend_on, resolved
from tests.mock_backends import FakeTask, text
from tests.test_backend_a2a_tasks import task

pytestmark = pytest.mark.unit

ASKED = PendingInput(input_id="reply", kind="question", prompt="which namespace?")


def waiting(caller: str = "default/alice@sub.claude") -> FakeTask:
    """A task whose remote task rt-1 asks a question."""
    state = {
        "cursor": "rc-1",
        "task_id": "rt-1",
        "remote_state": "TASK_STATE_INPUT_REQUIRED",
    }
    return FakeTask(
        task_id="tsk_hotline_9",
        context_id="ctx_hotline_9",
        caller=caller,
        tenant="work",
        backend_state=state,
        pending_inputs=[ASKED],
    )


async def test_an_answer_is_a_send_message_on_the_task() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("COMPLETED", "checked kube-system")]
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        result = await backend.answer(agent, waiting(), {"reply": "yes, go on"}, None)
    (seen,) = mock.seen
    message = seen.params["message"]
    assert seen.method == "SendMessage"
    assert (message["parts"], message["taskId"], message["contextId"]) == (
        [{"text": "yes, go on"}],
        "rt-1",
        "rc-1",
    )
    assert seen.params["configuration"] == {"returnImmediately": True}
    assert (result.state, text(result)) == (TaskState.COMPLETED, "checked kube-system")


async def test_an_answer_to_an_unknown_input_is_refused() -> None:
    mock = A2AMock()
    agent = await resolved([KAGENT], [FOO])
    async with backend_on(mock.app) as backend:
        with pytest.raises(UnknownInputError):
            await backend.answer(agent, waiting(), {"call-1": True}, None)
    assert (mock.card_reads, mock.seen) == (0, []), "refused before any request"


async def test_with_the_sender_off_nothing_names_who_sends() -> None:
    """BCK-38: no user, subject, identity or inbox, and none of Hotline's ids."""
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("INPUT_REQUIRED", "which?"), task("COMPLETED")]
    agent = await resolved([KAGENT], [FOO])
    pending = waiting()
    async with backend_on(mock.app) as backend:
        await backend.send(agent, pending, "check the pods")
        await backend.answer(agent, pending, {"reply": "kube-system"}, None)
    for seen in mock.seen:
        assert "metadata" not in seen.params
        said = json.dumps([seen.params, seen.headers])
        for told in (
            "alice",
            "sub",
            "claude",
            "work",
            "tsk_hotline_9",
            "ctx_hotline_9",
        ):
            assert told not in said


async def test_with_the_sender_on_metadata_names_the_plain_caller() -> None:
    mock = A2AMock()
    mock.answers["SendMessage"] = [task("INPUT_REQUIRED", "which?"), task("COMPLETED")]
    agent = await resolved([KAGENT], [{**FOO, "sender": True}])
    pending = waiting()
    async with backend_on(mock.app) as backend:
        await backend.send(agent, pending, "check the pods")
        await backend.answer(agent, pending, {"reply": "kube-system"}, None)
    assert [s.params["metadata"] for s in mock.seen] == [
        {"hotline_sender": "default/alice"},
        {"hotline_sender": "default/alice"},
    ]
