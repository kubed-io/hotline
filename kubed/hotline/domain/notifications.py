"""A notification: what a notifier sends while mail waits in an inbox nobody reads
(MAIL-36, MAIL-37). It never carries the message's text."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

# ``from_`` is ``from`` on every dump (pydantic 2.11+), and still takes its name.
STRICT = ConfigDict(
    extra="forbid", frozen=True, validate_by_name=True, serialize_by_alias=True
)


class Sender(BaseModel):
    """The oldest waiting message's sender: its address and its sign-in (AUTH-1),
    null for a sender with none."""

    model_config = STRICT

    name: str = Field(description="The sender's address, as display writes it.")
    subject: str | None = Field(None, description="The sender's sign-in subject.")
    username: str | None = Field(None, description="The sender's sign-in user name.")


class Notification(BaseModel):
    """MAIL-37. Every dump writes ``from_`` as ``from``."""

    model_config = STRICT

    tenant: str
    address: str = Field(description="The inbox's address, as display writes it.")
    waiting: int = Field(ge=1, description="The messages that wait.")
    task_id: str = Field(description="The oldest waiting message's task.")
    from_: Sender = Field(alias="from")
    notification_id: str
    repeat: int = Field(ge=0, description="Counts from 0.")


class NotificationSeries(BaseModel):
    """A box's notification series (STA-1's ``notify:`` row, MAIL-36): the mail
    tasks it holds that are still ``submitted``, and the repeat that goes out next."""

    model_config = STRICT

    tenant: str
    member_key: str = Field(description="The member whose box it is (MAIL-6).")
    address: str = Field(description="The box's address as the series began.")
    notification_id: str
    repeat: int = Field(ge=0, description="The number the next repeat goes out as.")
    waiting: list[str] = Field(
        description="The ids of the box's mail tasks still submitted, oldest first."
    )
