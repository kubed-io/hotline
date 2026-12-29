"""What the hub keeps: a task, a conversation's cursor, an inbox and a listen grant
(DOM-8, DOM-9, MCP-43)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .content import Artifact, Message, PendingInput
from .states import TaskState

STRICT = ConfigDict(extra="forbid")


class Person(BaseModel):
    """Who signed in to send a task (DOM-8, AUTH-7): never a token."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str
    username: str


class TaskRecord(BaseModel):
    """One task, as stored. ``backend_state`` never leaves the hub."""

    model_config = STRICT

    tenant: str = Field(description="The tenant it lives in (TNT-4).")
    task_id: str
    context_id: str
    agent: str
    caller: str
    sender: Person | None = Field(
        None, description="Who sent it, when signed in (DOM-8); never changed."
    )
    state: TaskState
    version: int = Field(0, description="Raised by one on every write.")
    turn: int = Field(0, description="The turn running or last run, from 1.")
    runner_key: str | None = Field(
        None, description="The Docket key running the current turn (STA-9)."
    )
    job: str | None = Field(
        None,
        description="The backend job a pending turn waits on, such as a response id "
        "(BCK-32): set by the pending result, cleared by the job's result. Never "
        "returned to a caller.",
    )
    told: str | None = Field(
        None,
        description="<state>:<turn> (a submitted one also names the turn it waits "
        "to run), what its sender was last given of it: by a "
        "door's return, or by its outcome in the sender's inbox (MAIL-34); None "
        "while no call has returned it. Never returned to a caller.",
    )
    box: str | None = Field(
        None,
        description="The inbox's address, <namespace>/<name>, whose box holds its "
        "message; None for a turn.",
    )
    needs_answer: bool = Field(
        True,
        description="Whether its sender wants an answer; false for mail that ends "
        "when it is taken (MAIL-43).",
    )
    queue: bool = Field(
        False,
        description="Whether it waits its turn in its conversation's queue "
        "(STA-17); false for mail. Never returned to a caller.",
    )
    status_message: str | None = None
    messages: list[Message] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    pending_inputs: list[PendingInput] = Field(default_factory=list)
    backend_state: dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str


class ContextRecord(BaseModel):
    """A conversation with one agent, keyed by ``(caller, agent, context_id)``."""

    model_config = STRICT

    latest_task_id: str
    backend_cursor: str | None = None
    updated_at: str


class InboxRecord(BaseModel):
    """An inbox (MAIL-23): a name that has been used, under its tenant (STA-1)."""

    model_config = STRICT

    tenant: str = Field(description="The tenant it lives in (TNT-4).")
    address: str = Field(description="The inbox's address, `<namespace>/<name>`.")
    created_at: str
    user: str | None = Field(
        None, description="Its user part (MAIL-24); None for a plain identity."
    )
    sub: str | None = Field(
        None,
        description="Its subject's `sub` as a slug, for MAIL-24's collision rule; "
        "a value, never a key.",
    )
    client: str | None = Field(None, description="Its client (AUTH-4).")


class ListenGrant(BaseModel):
    """A listen address's grant, kept by its SHA-256 until it is taken or lapses
    (MCP-43, STA-1): whose inbox it opens, and the prefix of the read that made it."""

    model_config = STRICT

    tenant: str = Field(description="The tenant it lives in (TNT-4).")
    identity: str = Field(description="The inbox it opens, an identity (STA-1).")
    prefix: str | None = Field(
        description="The resource prefix of the read that made it (GW-11), if any."
    )
    expires_at: datetime


class TaskPage(BaseModel):
    """One page of a caller's tasks, newest first."""

    model_config = STRICT

    tasks: list[TaskRecord]
    next_page_token: str = ""
    total: int
