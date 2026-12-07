"""What a front door asks the hub for, whichever protocol it arrived on.

The MCP tools and the A2A methods each translate their own wire shape into these, so
the rules (MCP-9) are written once, in the hub.
"""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict

from .states import TaskState

STRICT = ConfigDict(extra="forbid")

Decision = Literal["approve", "reject"]


class SendRequest(BaseModel):
    """A message for an agent, or the answer to one of its pending inputs."""

    model_config = STRICT

    to: str
    message: str | None = None
    context_id: str | None = None
    task_id: str | None = None
    decision: Decision | None = None
    input_id: str | None = None


class TaskQuery(BaseModel):
    """Which of a caller's tasks to list (A2A-13)."""

    model_config = STRICT

    agent: str
    context_id: str | None = None
    state: TaskState | None = None
    updated_after: AwareDatetime | None = None
    page_size: int = 50
    page_token: str = ""
