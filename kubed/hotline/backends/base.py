"""The backend interface: what an adapter to a remote agent implements.

A backend is a class that subclasses ``Backend``, names its ``kind``, and is named in
the ``backends.hotline.kubed.io`` entry-point group of its distribution::

    [project.entry-points."backends.hotline.kubed.io"]
    my_kind = "my_package.backend:MyBackend"

That is the whole registration. Hotline's own ``openai_responses`` is registered the
same way, in its own ``pyproject.toml``.

A backend is to a ``backends`` entry what a kubed-mcp ``Component`` is to a config
section: it names the model its entries are validated as (``config``), a connection.
An agent names one of those entries, and at load it is resolved into one value of
that model (BCK-27), which is what the backend is handed on every call. One instance
serves every agent of its kind. The container builds it, so its ``__init__`` takes
what it needs by annotation (the package docstring lists what Hotline registers) and
holds no agent.

It touches no store and knows nothing of callers or contexts (BCK-19): the hub hands
it the part of a task it needs and stores what comes back.
"""

from __future__ import annotations

import binascii
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import (
    Annotated,
    Any,
    ClassVar,
    Generic,
    Literal,
    Protocol,
    TypeVar,
    runtime_checkable,
)
from urllib.parse import urlsplit

from kubed.mcp import ConfigError
from kubed.mcp import Field as Item
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic.json_schema import SkipJsonSchema

from ..domain import (
    AgentCapabilities,
    AgentSkill,
    Artifact,
    InvalidSelection,
    Message,
    PendingInput,
    TaskState,
    accepts_of,
)
from ..domain.tenant import SLUG
from .outbound import Origin

# Every config model: an unknown key fails the load, and a rejected value is never
# echoed into the error (CFG-1). A validator's own text must not quote the value
# either: kubed-mcp keeps it as written.
STRICT = ConfigDict(extra="forbid", hide_input_in_errors=True)

# A ``{key}`` placeholder's key, and so a ``params`` key (CFG-16).
PARAM_KEY = r"^\w+$"

# A placeholder in a URL field: ``{key}``, filled when an agent resolves (CFG-16).
PLACEHOLDER = re.compile(r"\{(\w+)\}")

# A URL field that is one placeholder and nothing else: a whole URL from ``params``,
# checked only once filled (CFG-3).
WHOLE = re.compile(r"^\{(\w+)\}\Z")

AuthType = Literal["none", "bearer", "header"]


def _http_url(value: str, info: ValidationInfo) -> str:
    """CFG-3: an http or https URL with a host and no userinfo. Each ``{key}``
    placeholder reads as ``x``, so a placeholder may stand in the host. A value that
    is one whole placeholder is left unchecked until ``resolve`` fills it: there it is
    checked as any other. The message never quotes the value."""
    if WHOLE.match(value) and not (info.context or {}).get("resolving"):
        return value
    try:  # urllib's own messages quote the netloc, userinfo included
        parts = urlsplit(PLACEHOLDER.sub("x", value))
        host = parts.hostname
    except ValueError:
        raise ValueError("must be an http or https URL") from None
    if "@" in parts.netloc:
        raise ValueError("must not embed a credential: put it in auth")
    if parts.scheme not in ("http", "https") or not host:
        raise ValueError("must be an http or https URL")
    return value


AgentUrl = Annotated[str, AfterValidator(_http_url)]
"""A URL field of a backend: checked with its placeholders read as ``x``, unless it is
one whole placeholder, and again filled when an agent resolves (CFG-3)."""


def _no_placeholder(value: str) -> str:
    """No ``{placeholder}``: no agent fills one."""
    if PLACEHOLDER.search(value):
        raise ValueError("must not hold a placeholder")
    return value


NOT_A_SECRET = "events_secret is not a Standard Webhooks secret"

# CFG-22: the old way to name a variable, refused where it is still written.
ENV_GONE = "{env: NAME} is no longer read: write env://NAME in its place"

# CFG-23: what a turn that needs a credential it can't read fails with.
NO_CREDENTIAL = "the agent's backend has no credential"


class NoCredential(Exception):
    """A credential that can't be read: its reference found nothing (CFG-21, CFG-23).
    It never carries the read's own error, whose text names the reference."""


class BackendConfig(BaseModel):
    """A connection: one entry of the config's ``backends``, what every kind has
    (CFG-15).

    A backend subclasses it, narrows ``kind`` to a ``Literal`` of its own, and adds
    its own fields. Keep ``model_config = STRICT`` in the subclass. ``url_fields``
    lists the fields that may hold ``{key}`` placeholders (CFG-16).

    An agent resolves into one value of this model (BCK-27): the entry, with the
    agent's own settings over it, its placeholders filled, and the agent's
    ``name``, ``title`` and ``namespace``.
    """

    model_config = STRICT

    name: str = Field(pattern=SLUG, description="Unique across the backends.")
    kind: str = Field(description="The installed backend this connection is for.")
    queue: bool = Field(
        True,
        description="Whether a second message in a conversation waits for the tasks "
        "before it (BCK-31); false sends it at once.",
    )
    job_timeout: float = Field(
        3600,
        gt=0,
        description="Seconds a whole job may take, from its turn's send to its "
        "result (BCK-34); it matters only for a turn the agent goes on with in the "
        "background.",
    )
    events_secret: SecretStr | None = Item(
        None,
        doc="Set, the entry takes signed events (BCK-35): a Standard Webhooks secret, "
        "base64 after an optional whsec_, as written or a reference (env://NAME, "
        "file://PATH) read for each event.",
        references="optional",
    )
    # Not in the schema, and refused on a backends entry: only resolving sets them.
    title: SkipJsonSchema[str | None] = Field(
        None, description="Set when an agent resolves it."
    )
    namespace: SkipJsonSchema[str] = Field(
        "default", description="Set when an agent resolves it."
    )
    backend: SkipJsonSchema[str | None] = Field(
        None, description="Set when an agent resolves it."
    )
    origins: SkipJsonSchema[tuple[Origin, ...] | None] = Field(
        None, description="Set when a live agent resolves it: its source's."
    )
    networks: SkipJsonSchema[tuple[str, ...] | None] = Field(
        None, description="Set when a live agent resolves it: its source's (BCK-37)."
    )

    url_fields: ClassVar[tuple[str, ...]] = ()
    """The fields that may hold placeholders."""

    @field_validator("events_secret", mode="before")
    @classmethod
    def _check_events_secret(cls, secret: Any) -> Any:
        """CFG-15, CFG-22: ``{env: NAME}`` is refused. Only a literal is checked, as
        written: after an optional ``whsec_`` it is base64 and not empty. A reference
        arrives as a ``SecretStr`` and is never read here (CFG-21). The text quotes
        nothing."""
        if isinstance(secret, Mapping):
            raise ValueError(ENV_GONE)
        if isinstance(secret, str):
            value = secret.removeprefix("whsec_")
            try:
                binascii.a2b_base64(value, strict_mode=True)
            except (binascii.Error, ValueError):
                value = ""
            if not value:
                raise ValueError(NOT_A_SECRET)
        return secret

    @model_validator(mode="before")
    @classmethod
    def _agents_fields_only_by_resolving(cls, data: Any, info: ValidationInfo) -> Any:
        """An unknown key fails the load (CFG-1), and these five are an agent's: a
        value other than the default is refused unless ``resolve`` is validating."""
        if not isinstance(data, Mapping) or (info.context or {}).get("resolving"):
            return data
        for key, default in (
            ("title", None),
            ("namespace", "default"),
            ("backend", None),
            ("origins", None),
            ("networks", None),
        ):
            if key in data and data[key] != default:
                raise ValueError(f"{key} is an agent's, not a backend's")
        return data


class AgentAuth(BaseModel):
    """How Hotline authenticates to an agent's endpoint."""

    model_config = STRICT

    type: AuthType = "none"
    header: str = "Authorization"
    token: SecretStr | None = Item(
        None,
        doc="Required unless type is none: the token as written, or a reference "
        "(env://NAME, file://PATH) read each time it is sent.",
        references="optional",
    )

    @field_validator("token", mode="before")
    @classmethod
    def _no_env_form(cls, token: Any) -> Any:
        """CFG-22: ``{env: NAME}`` is refused, quoting nothing of it."""
        if isinstance(token, Mapping):
            raise ValueError(ENV_GONE)
        return token

    @model_validator(mode="before")
    @classmethod
    def _a_type_needs_its_token(cls, data: Any) -> Any:
        """Only a literal is checked: a reference arrives as a ``SecretStr``, and is
        never read here (CFG-21). The token kept is the token as written."""
        if not isinstance(data, Mapping):
            return data
        kind = data.get("type", "none")
        if kind not in ("bearer", "header"):
            return data  # none needs no token; an unknown type fails at its field
        token = data.get("token")
        if token is None or (isinstance(token, str) and not token.strip()):
            raise ValueError(f"auth type {kind} needs a token")
        return data


def auth_headers(auth: AgentAuth) -> dict[str, str]:
    """BCK-2: ``bearer`` sends ``Bearer <token>``, ``header`` the bare token. A
    reference is read here, on each call, so a rotated secret is seen (CFG-21).

    Raises:
        NoCredential: the token's reference found nothing (CFG-23). Nothing is sent.
    """
    token = auth.token
    if auth.type == "none" or token is None:
        return {}
    try:
        secret = token.get_secret_value()
    except ConfigError:
        # Its text names the reference: none of it goes on.
        raise NoCredential(NO_CREDENTIAL) from None
    return {auth.header: f"Bearer {secret}" if auth.type == "bearer" else secret}


class HttpBackendConfig(BackendConfig):
    """A connection over HTTP: the base most backends' entries subclass."""

    url: AgentUrl = Field(description="The agent's endpoint.")
    auth: AgentAuth = Field(default_factory=AgentAuth)
    timeout: float = Field(300, gt=0, description="Seconds per HTTP request.")

    url_fields: ClassVar[tuple[str, ...]] = ("url",)


def _agent_properties(schema: dict[str, Any]) -> None:
    """Shows each installed kind's ``agent_fields`` on an agent entry (CFG-8)."""
    from .discovery import discover  # discovery imports this module

    properties = schema.setdefault("properties", {})
    for backend in discover().values():
        fields = backend.config.model_json_schema().get("properties", {})
        for name in backend.agent_fields:
            properties.setdefault(name, fields[name])


class AgentEntry(BaseModel):
    """One entry of the config's ``agents`` (CFG-8): the agent's card fields, the
    backend that carries it, and its ``params``.

    The schema also lists each installed kind's ``agent_fields`` (``model`` and ``body``
    for ``openai_responses``), the settings an agent may set for itself. A setting its
    backend's kind doesn't list fails the load naming it (BCK-27).
    """

    # Undeclared keys are kept in settings: kubed-mcp refuses a config model that
    # allows unknown keys, so this one forbids them and gathers them before it
    # validates.
    model_config = ConfigDict(
        extra="forbid", hide_input_in_errors=True, json_schema_extra=_agent_properties
    )

    name: str = Field(pattern=SLUG, description="Unique within its namespace.")
    title: str | None = Field(None, description="Display name; the name when unset.")
    description: str = Field(description="What callers and models route by.")
    enabled: bool = Field(
        True, description="A disabled agent is listed offline and refuses messages."
    )
    namespace: str = Field(
        "default", pattern=SLUG, description="The address's namespace (MAIL-1)."
    )
    backend: str = Field(
        pattern=SLUG, description="The name of the backends entry that carries it."
    )
    tenants: list[Annotated[str, Field(pattern=SLUG)]] | None = Field(
        None,
        min_length=1,
        description="The tenants the agent is in (TNT-5); in every tenant when unset. "
        "Elsewhere it is unknown. Each is its own agent there, with its own tasks "
        "and contexts.",
    )
    accepts: str | None = Field(
        None,
        description="Who may send to the agent (TNT-12): a selection in "
        "Hotline-Agents' grammar, matched against the caller's address. "
        "Every caller in its tenant when unset; an answer always passes.",
    )
    # kubed.mcp.Field refuses json_schema_extra, so "references" is written here as
    # it writes it: a value is a reference only when a connection answers its scheme.
    params: dict[str, str | SecretStr] = Field(
        default_factory=dict,
        description="Values for the backend's {key} placeholders (CFG-16). A "
        "credential goes in as a reference (env://NAME, file://PATH), which Hotline "
        "keeps secret.",
        json_schema_extra={
            "propertyNames": {"pattern": PARAM_KEY},
            "references": "optional",
        },
    )
    skills: list[AgentSkill] = Field(
        default_factory=list, description="A2A skills; one default when empty."
    )
    # Not in the schema: _agent_properties shows each kind's agent_fields instead.
    settings: SkipJsonSchema[dict[str, Any]] = Field(
        default_factory=dict,
        description="The per-agent settings: every key not declared above.",
    )

    @model_validator(mode="before")
    @classmethod
    def _gather_settings(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        settings = {k: v for k, v in data.items() if k not in cls.model_fields}
        if not settings:
            return data
        kept = {k: v for k, v in data.items() if k in cls.model_fields}
        given = kept.get("settings", {})
        if not isinstance(given, Mapping):
            return data  # the field's own check names it
        return {**kept, "settings": {**given, **settings}}

    @field_validator("accepts")
    @classmethod
    def _accepts_is_a_selection(cls, accepts: str | None) -> str | None:
        """Names its item by position only, never its text (TNT-12)."""
        try:
            accepts_of(accepts)
        except InvalidSelection as refused:
            raise ValueError(str(refused)) from None
        return accepts

    @field_validator("params", mode="before")
    @classmethod
    def _no_env_form(cls, params: Any) -> Any:
        """CFG-22: a ``{env: NAME}`` value is refused at the field, so the error names
        ``params`` and never the key or the value."""
        if isinstance(params, Mapping) and any(
            isinstance(value, Mapping) for value in params.values()
        ):
            raise ValueError(ENV_GONE)
        return params

    @field_validator("params")
    @classmethod
    def _params_keys_are_placeholder_keys(
        cls, params: dict[str, str | SecretStr]
    ) -> dict[str, str | SecretStr]:
        """A key's own pattern error would put the key in its location, so this
        checks them, and names none: a misplaced secret is never echoed. A value
        is never read here (CFG-21)."""
        if not all(re.fullmatch(PARAM_KEY, key) for key in params):
            raise ValueError("a params key must be letters, digits or underscores")
        return params

    @model_validator(mode="after")
    def _title_defaults_to_name(self) -> AgentEntry:
        if self.title is None:
            self.title = self.name
        return self


@runtime_checkable
class BackendTask(Protocol):
    """The part of ``domain.TaskRecord`` a backend reads."""

    task_id: str
    context_id: str
    caller: str
    tenant: str
    backend_state: Mapping[str, Any]
    pending_inputs: Sequence[PendingInput]


class TurnResult(BaseModel):
    """What one backend exchange came to.

    ``backend_state`` is the whole new state, never a patch. Its keys are the
    backend's own but for ``cursor``, which the hub copies to the context record and
    hands back on that context's next task. ``forget_context`` tells the hub the
    backend no longer has the conversation.

    A result with ``job`` set is pending, whatever its ``state``: the agent goes on
    with the turn in the background, and ``check`` reads where it stands (BCK-1,
    BCK-32). ``check_after`` is the seconds the agent asked to wait before the next
    check, or None.
    """

    model_config = ConfigDict(extra="forbid")

    state: TaskState
    message: Message | None = None
    artifacts: list[Artifact] = Field(default_factory=list)
    pending_inputs: list[PendingInput] = Field(default_factory=list)
    status_message: str | None = None
    backend_state: dict[str, Any] = Field(default_factory=dict)
    cursor: str | None = None
    forget_context: bool = False
    job: str | None = None
    check_after: float | None = None


@dataclass(frozen=True)
class JobEvent:
    """What an event's body said of a background job (BCK-1, BCK-35): its ``job``,
    the task's ``tenant`` and ``task_id`` when the body carries them, and the body's
    whole response as ``payload`` when it holds one."""

    job: str
    tenant: str | None = None
    task_id: str | None = None
    payload: dict[str, Any] | None = None


# The status of a check on a backend with no background jobs (BCK-1).
NO_JOBS = "the agent's backend has no background jobs"


# Called with the agent's text so far, by a backend that streams.
Progress = Callable[[str], Awaitable[None]]


class UnknownInputError(LookupError):
    """``answer`` was given an ``input_id`` the task has no pending input for."""


# An answer to one pending input: a bool for an approval, a string for a question.
Answer = bool | str


A = TypeVar("A", bound=BackendConfig)


class Backend(ABC, Generic[A]):
    """One kind of remote agent, spoken to in its own protocol (BCK-1).

    A failure the agent or the network caused is a ``TurnResult`` in ``failed`` with
    a ``status_message``, never an exception. The hub removes URL userinfo and the
    entry's secrets from every ``status_message``, message, pending input and
    artifact before it is stored (BCK-15).
    """

    kind: ClassVar[str]
    """The ``kind`` a backends entry names, and this class's entry-point name."""

    config: ClassVar[type[BackendConfig]] = BackendConfig
    """The model a backends entry of this kind, and an agent resolved on it, is
    validated as."""

    agent_fields: ClassVar[tuple[str, ...]] = ()
    """The fields of ``config`` an agent entry may set for itself, over its backend
    entry's (BCK-22)."""

    capabilities: ClassVar[AgentCapabilities] = AgentCapabilities()
    """What a caller is told an agent of this kind can do (DOM-3)."""

    @abstractmethod
    async def send(
        self,
        agent: A,
        task: BackendTask,
        text: str,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """A new turn carrying a user message."""

    async def answer(
        self,
        agent: A,
        task: BackendTask,
        answers: Mapping[str, Answer],
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """The answers to one or more pending inputs, by ``input_id`` in the caller's
        order, and ``reason``, the caller's text or None (BCK-1). Inputs left out
        stay pending. A backend that never returns ``input_required`` leaves this as
        it is.

        Raises:
            UnknownInputError: an ``input_id`` in ``answers`` isn't pending on
                ``task``, raised before any request.
        """
        raise UnknownInputError(next(iter(answers), ""))

    async def cancel(self, agent: A, task: BackendTask) -> None:
        """Best effort: stops what the backend can stop, and never raises (BCK-16).
        The hub has already marked the task cancelled."""

    async def check(
        self,
        agent: A,
        task: BackendTask,
        payload: Mapping[str, Any] | None = None,
    ) -> TurnResult:
        """Where the job of ``task``'s pending turn stands (BCK-1, BCK-33): pending
        again (``job`` set), or the turn's result. Given ``payload``, an event's
        whole response, it maps that without a request (BCK-35). A failure is a
        result, never an exception. The default fails the turn: no job of this
        kind ever runs."""
        state = dict(task.backend_state)
        return TurnResult(
            state=TaskState.FAILED,
            status_message=NO_JOBS,
            backend_state=state,
            cursor=state.get("cursor"),
        )

    def event(self, entry: A, body: Mapping[str, Any]) -> JobEvent | None:
        """What an event's body, signed for the backends entry ``entry``, says of a
        job (BCK-35), or None for a body it reads nothing from: the default."""
        return None
