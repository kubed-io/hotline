"""A box's wake (MAIL-7 to MAIL-9, MAIL-17): the record, what shows of it, a waker's
claim and the event that goes out.

Pure pydantic: no I/O. How a record is stored is the hub's.
"""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    model_validator,
)

WakeState = Literal["pending", "claimed", "stuck"]


class WakeRecord(BaseModel):
    """One box's wake, as stored at ``t:<tenant>:wake:<member_key>``."""

    model_config = ConfigDict(extra="forbid")

    tenant: str = Field(description="The tenant it lives in (TNT-7).")
    member_key: str
    agent: str = Field(description="The box's canonical address.")
    state: WakeState
    since: str = Field(description="When the current attempt went out.")
    attempt: int = Field(ge=1)
    waiting: int = Field(
        ge=0, description="The most mail the box has held during this wake."
    )
    task_id: str | None = Field(None, description="The latest mail's task, if any.")
    message_id: str | None = Field(
        None, description="The latest mail's message, if any."
    )
    by: str | None = None
    ref: str | None = None
    note: str | None = None


class WakeView(BaseModel):
    """What a box shows of its wake."""

    member_key: str
    state: WakeState
    since: str
    attempt: int
    waiting: int = Field(
        description="The most mail the box has held during this wake: an ack does not "
        "lower it. Not the card's top-level `waiting`, which is the mail in the box "
        "now."
    )
    by: str | None = None
    ref: str | None = None
    note: str | None = None

    @classmethod
    def of(cls, record: WakeRecord) -> Self:
        return cls(
            member_key=record.member_key,
            state=record.state,
            since=record.since,
            attempt=record.attempt,
            waiting=record.waiting,
            by=record.by,
            ref=record.ref,
            note=record.note,
        )


def _known_fields_only(model: type[BaseModel], data: Any) -> Any:
    """An unknown field is refused with a fixed text: pydantic's own names the field
    the client sent."""
    if isinstance(data, dict) and not set(data) <= set(model.model_fields):
        raise ValueError("an unknown field")
    return data


class WakeClaim(BaseModel):
    """A waker's answer to a wake (MAIL-17): who took it, and with what. ``failed``
    says it could not start the agent, which marks the wake ``stuck``. ``attempt``
    refuses a claim for a wake that has since been sent again."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={"examples": [{"by": "runner"}]},
    )

    by: StrictStr = Field(min_length=1, max_length=128, description="Who claims it.")
    ref: StrictStr | None = Field(
        None, max_length=512, description="What it started: a job, a run."
    )
    note: StrictStr | None = Field(None, max_length=1024)
    failed: StrictBool = Field(False, description="It could not start the agent.")
    attempt: StrictInt | None = Field(
        None, ge=1, description="The attempt the waker heard; a later one refuses."
    )

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)

    @model_validator(mode="after")
    def _failure_says_why(self) -> Self:
        if self.failed and not self.note:
            raise ValueError("a failed claim needs a note")
        return self


class WakeEvent(BaseModel):
    """What goes out on the tenant's ``wake`` topic and to a namespace's webhook
    (MAIL-7)."""

    tenant: str
    member_key: str = Field(
        description="What a waker claims with; the token stays secret."
    )
    agent: str
    namespace: str
    name: str
    labels: dict[str, str] = Field(default_factory=dict)
    task_id: str | None = None
    message_id: str | None = None
    waiting: int
    attempt: int
