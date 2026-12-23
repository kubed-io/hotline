"""A member of the directory: a session or a job that others can mail (MBR-1, MBR-2).

Pure pydantic and token helpers: no I/O. A member's token is shown once; only its
SHA-256 is kept.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from .errors import InvalidSelection

MemberStatus = Literal["online", "busy"]

# ``backends.base.SLUG``: this package imports no backend.
SLUG = r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$"
HARNESS = r"^[a-z][a-z0-9-]{0,31}$"
LABEL_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,62}$")
MAX_LABELS = 32
MAX_LABEL_VALUE = 256
MAX_TITLE = 200
MAX_MEMBER_ID = 200
NAME_MAX = 64
# MBR-24: a label never holds the registering session's id.
SESSION_LABEL = "a label value is never the session id"
# The membership tools, listed beside the agent tools in the ``agents`` mode (MCP-4):
# no agent or member takes either name, or its tool would be shadowed (MAIL-15).
MEMBER_TOOLS = ("join", "leave")
TOOL_NAME = "that name belongs to a Hotline tool"


def slug_of(text: str) -> str:
    """A name from free text: lowercase, runs of anything but ``a-z0-9`` as one
    ``-``, trimmed of ``-``, cut to 64 and trimmed again. Empty when nothing is left."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug[:NAME_MAX].strip("-")


def has_control(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


def _known_fields_only(model: type[BaseModel], data: Any) -> Any:
    """An unknown field is refused with a fixed text: pydantic's own names the field
    the client sent."""
    if isinstance(data, dict) and not set(data) <= set(model.model_fields):
        raise ValueError("an unknown field")
    return data


def _check_member_id(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_MEMBER_ID:
        raise ValueError("member_id is at most 200 characters")
    if has_control(value) or any(c.isspace() for c in value):
        raise ValueError("member_id holds no whitespace or control character")
    return value


def _check_title(value: str | None) -> str | None:
    if value is None:
        return None
    if len(value) > MAX_TITLE:
        raise ValueError("title is at most 200 characters")
    if has_control(value):
        raise ValueError("title holds no control character")
    return value


class MemberRecord(BaseModel):
    """One member, as stored. ``token_hash`` never leaves the hub."""

    model_config = ConfigDict(extra="forbid")

    tenant: str = Field(description="The tenant it lives in (TNT-7).")
    member_key: str
    namespace: str
    name: str
    member_id: str | None = None
    harness: str | None = None
    joined: bool = Field(False, description="Made by a join, not a self-registration.")
    aliased: bool = Field(
        False, description="Named by an alias: a heartbeat's title never renames it."
    )
    left: bool = False
    title: str = ""
    status: MemberStatus = "online"
    labels: dict[str, str] = Field(default_factory=dict)
    accepts: str | None = None
    token_hash: str
    created_at: str
    updated_at: str


class Joined(BaseModel):
    """What a register or join answers: the key, the token (once) and the address."""

    member_key: str
    member_token: str = Field(repr=False)
    address: str


def new_token() -> str:
    return f"mtk_{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def token_matches(record: MemberRecord, token: str | None) -> bool:
    """Whether ``token`` is the record's, in constant time. False for none."""
    if not token:
        return False
    return hmac.compare_digest(hash_token(token), record.token_hash)


class Registration(BaseModel):
    """A join or a session's registration (MBR-3, MBR-20). Without ``member_id`` it is
    a join: ``name`` is required and ``alias`` refused. With one it is a session
    registering itself: ``harness`` is required, ``alias`` optional, ``name`` refused.
    Every refusal's text is fixed: it quotes nothing the client sent."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={"examples": [{"namespace": "default", "name": "alice"}]},
    )

    member_id: str | None = None
    harness: str | None = Field(None, pattern=HARNESS)
    namespace: str = Field(pattern=SLUG)
    name: str | None = Field(None, pattern=SLUG)
    alias: str | None = Field(None, pattern=SLUG)
    title: str = ""
    status: MemberStatus = "online"
    labels: dict[str, str] = Field(default_factory=dict)
    accepts: str | None = Field(
        None,
        description="Who may send to this member: a selection of senders (TNT-12).",
    )

    _member_id = field_validator("member_id")(staticmethod(_check_member_id))
    _title = field_validator("title")(staticmethod(_check_title))

    @field_validator("labels", mode="before")
    @classmethod
    def _label_types(cls, value: Any) -> Any:
        """Pydantic's own text for a non-string names the client's key."""
        if isinstance(value, dict) and not all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()
        ):
            raise ValueError("a label key and its value are strings")
        return value

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > MAX_LABELS:
            raise ValueError("labels hold at most 32 keys")
        for key, text in value.items():
            if not LABEL_KEY.fullmatch(key):
                raise ValueError(
                    "a label key is 1 to 63 of A-Za-z0-9._/- from a letter or digit"
                )
            if len(text) > MAX_LABEL_VALUE:
                raise ValueError("a label value is at most 256 characters")
            if has_control(text):
                raise ValueError("a label value holds no control character")
        return value

    @field_validator("accepts")
    @classmethod
    def _accepts(cls, value: str | None) -> str | None:
        from .selection import accepts_of  # selection imports this module

        try:
            accepts_of(value)
        except InvalidSelection as refused:
            raise ValueError(str(refused)) from None
        return value

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)

    @model_validator(mode="after")
    def _join_or_session(self) -> Self:
        if self.member_id is None:
            if self.name is None:
                raise ValueError("name is required for a join")
            if self.alias is not None:
                raise ValueError(
                    "alias is for a registering session; a join takes name"
                )
            return self
        if self.harness is None:
            raise ValueError("harness is required with a member_id")
        if self.name is not None:
            raise ValueError("name is for a join; a registering session takes alias")
        if not self.member_id.startswith(f"{self.harness}:"):
            raise ValueError("member_id starts with the harness and a colon")
        # The session id is the session's credential, and labels are public (MBR-18):
        # a label that holds it, in any case, would publish it (MBR-24). The whole
        # ``member_id`` holds it too.
        session = self.member_id.partition(":")[2].casefold()
        if session and any(session in v.casefold() for v in self.labels.values()):
            raise ValueError(SESSION_LABEL)
        return self


class Heartbeat(BaseModel):
    """What a heartbeat may change; nothing given changes nothing but the presence."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    title: str | None = None
    status: MemberStatus | None = None
    member_id: str | None = None

    _member_id = field_validator("member_id")(staticmethod(_check_member_id))
    _title = field_validator("title")(staticmethod(_check_title))

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)


class TakeRequest(BaseModel):
    """What an inbox take asks (MBR-3): up to ``count`` messages, waiting up to
    ``wait`` seconds when there is none. Types are strict, so ``"2"`` and ``true``
    are refused rather than coerced."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    count: StrictInt = Field(
        10, ge=1, le=1000, description="At most this many messages; 1 to 1000."
    )
    wait: StrictInt | StrictFloat = Field(
        0, description="Seconds to wait when the box is empty; capped by the hub."
    )

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)


class MailMessage(BaseModel):
    """One message a take hands over."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(description="The message id, for an ack.")
    from_: str | None = Field(None, alias="from", description="The sender's address.")
    task_id: str
    context_id: str | None = None
    text: str
    state: str | None = Field(
        None,
        description="A notice of your own task (MAIL-22): the state it reached. "
        "Absent on a message to you.",
    )
    pending_inputs: list[dict[str, Any]] | None = Field(
        None,
        description="A notice of a task waiting on your input: what it waits on, "
        "answered with send_message's task_id and inputs.",
    )


class Taken(BaseModel):
    """What a take answers when there is mail."""

    messages: list[MailMessage]


class AckRequest(BaseModel):
    """The message ids to acknowledge, as a take returned them."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={"examples": [{"ids": ["1734960000000-0"]}]},
    )

    ids: list[StrictStr] = Field(max_length=1000)

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)


class Acked(BaseModel):
    """How many messages an ack removed."""

    acked: int


class MemberSend(BaseModel):
    """A member's send: a message to ``to``, which answers the mail it holds from
    ``to`` when it has some (#15)."""

    model_config = ConfigDict(
        extra="forbid",
        hide_input_in_errors=True,
        json_schema_extra={"examples": [{"to": "default/assistant", "text": "Hello"}]},
    )

    to: StrictStr = Field(min_length=1, description="The address to send to.")
    text: StrictStr = Field(description="The message; not blank.")
    context_id: StrictStr | None = Field(
        None, description="Continue this conversation."
    )

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("text is not blank")
        return value

    @model_validator(mode="before")
    @classmethod
    def _known(cls, data: Any) -> Any:
        return _known_fields_only(cls, data)


class Sent(BaseModel):
    """What a send answers: its task, which an answer has completed."""

    task_id: str
    state: str = Field(description="The task's state: `completed` for an answer.")
