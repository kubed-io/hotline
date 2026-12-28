"""What the ``a2a`` backend says of another server's answers: its texts, word for word
from BCK-24 to BCK-26."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..a2a import wire
from ..a2a.mapping import message_from
from ..domain import TaskState
from .base import TurnResult

# BCK-24: a card with no interface Hotline speaks. {offered} lists each binding and
# version the card offered, or "none".
NO_INTERFACE = (
    "the agent's card offers no A2A 1.0 JSON-RPC interface (offered: {offered})"
)
# BCK-24: a card never read, for any answer that is not a card.
CARD_UNREAD = "the agent's card could not be read"
# BCK-25: the guard refused the interface; {reason} is its fixed reason.
REFUSED = "the agent's interface was refused: {reason}"
# BCK-25: a JSON-RPC error, named by its code alone.
RPC_ERROR = "the agent answered an error ({code})"
# BCK-25: a body that is JSON but no answer Hotline reads.
UNREAD_ANSWER = "the agent's response could not be read"
NOT_JSON = "the agent's response is not JSON"

# The keys of backend_state that name an open remote task (BCK-26).
_TASK_KEYS = ("task_id", "remote_state")


def result_of(answer: wire.Task | wire.Message, prior: Mapping[str, Any]) -> TurnResult:
    """The turn another server's answer comes to (BCK-26). ``prior`` is the task's
    ``backend_state``; the result keeps its ``cursor`` unless the answer names
    another context."""
    if isinstance(answer, wire.Message):
        # A message ends the turn, and leaves no remote task open.
        state = {k: v for k, v in prior.items() if k not in _TASK_KEYS}
        cursor = answer.context_id or prior.get("cursor")
        if cursor:
            state["cursor"] = cursor
        return TurnResult(
            state=TaskState.COMPLETED,
            message=message_from(answer),
            backend_state=state,
            cursor=cursor,
        )
    raise NotImplementedError("BCK-26: kubed-io/hotline#24")
