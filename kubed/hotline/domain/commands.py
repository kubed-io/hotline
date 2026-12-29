"""What a front door asks the hub for, whichever protocol it arrived on.

The MCP tools and the A2A methods each translate their own wire shape into these, so
the rules (MCP-9) are written once, in the hub.
"""

from __future__ import annotations

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .states import TaskState

STRICT = ConfigDict(extra="forbid")


class SendRequest(BaseModel):
    """A message for an agent, or the answer to a task's pending inputs (MCP-35).

    ``inputs`` answers pending inputs by ``input_id``: a bool for an approval, a
    string for a question. With ``task_id`` and no ``inputs``, ``message`` answers
    every pending input.

    ``needs_answer`` False is mail that is over once it is read, for an inbox only
    (MAIL-43). ``also_answers`` names the other messages an answer to the one
    ``task_id`` names covers (MAIL-44)."""

    model_config = STRICT

    to: str
    message: str | None = None
    context_id: str | None = None
    task_id: str | None = None
    inputs: dict[str, bool | str] | None = None
    needs_answer: bool = True
    also_answers: list[str] = Field(default_factory=list)


class RefuseRequest(BaseModel):
    """A refusal of the mail task ``task_id`` (MAIL-35): it ends ``rejected`` with
    ``reason`` as its status message."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={
            "examples": [
                {
                    "task_id": "tsk_0123456789abcdef0123456789abcdef",
                    "reason": "not for me",
                }
            ]
        },
    )

    task_id: str = Field(description="The mail task to refuse.")
    reason: str = Field(
        min_length=1, max_length=1000, description="Why; the sender is told it."
    )


class Delivery(BaseModel):
    """One delivery of a backend's signed event (BCK-35): its three Standard Webhooks
    headers, each empty when missing, and the raw body the signature covers."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    webhook_id: str
    timestamp: str
    signature: str
    body: bytes


class TaskQuery(BaseModel):
    """Which of a caller's tasks to list (A2A-13)."""

    model_config = STRICT

    agent: str
    context_id: str | None = None
    state: TaskState | None = None
    updated_after: AwareDatetime | None = None
    page_size: int = 50
    page_token: str = ""
