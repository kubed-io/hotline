"""The backend interface: what an adapter to a remote agent implements.

A backend is a class that subclasses ``Backend``, names its ``kind``, and is named in
the ``backends.hotline.kubed.io`` entry-point group of its distribution::

    [project.entry-points."backends.hotline.kubed.io"]
    my_kind = "my_package.backend:MyBackend"

That is the whole registration. Hotline's own ``openai_responses`` is registered the
same way, in its own ``pyproject.toml``.

A backend is to an agent entry what a kubed-mcp ``Component`` is to a config section:
it names the model its entries are validated as (``config``), and it is handed the
loaded entry on every call. One instance serves every agent of its kind. The
container builds it, so its ``__init__`` takes what it needs by annotation
(the package docstring lists what Hotline registers) and holds no agent.

It touches no store and knows nothing of callers or contexts (BCK-19): the hub hands
it the part of a task it needs and stores what comes back.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, ClassVar, Generic, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from ..domain import (
    AgentCapabilities,
    AgentSkill,
    Artifact,
    Message,
    PendingInput,
    TaskState,
)

# Every config model: an unknown key fails the load, and a rejected value is never
# echoed into the error (CFG-1). A validator's own text must not quote the value
# either: kubed-mcp keeps it as written.
STRICT = ConfigDict(extra="forbid", hide_input_in_errors=True)

SLUG = r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$"

AuthType = Literal["none", "bearer", "header"]


class AgentConfig(BaseModel):
    """One entry of the config's ``agents``: what every kind has (CFG-8).

    A backend subclasses it, narrows ``kind`` to a ``Literal`` of its own, and adds
    its own fields. Keep ``model_config = STRICT`` in the subclass.
    """

    model_config = STRICT

    name: str = Field(pattern=SLUG, description="Unique across the list.")
    title: str | None = Field(None, description="Display name; the name when unset.")
    description: str = Field(description="What callers and models route by.")
    enabled: bool = Field(
        True, description="A disabled agent is listed offline and refuses messages."
    )
    kind: str = Field(description="The backend that reaches this agent.")
    skills: list[AgentSkill] = Field(
        default_factory=list, description="A2A skills; one default when empty."
    )
    # TODO(kubed-io/hotline#3): title defaults to name once validated.


class EnvRef(BaseModel):
    """``{env: NAME}``: a credential read from the environment at load (CFG-2)."""

    model_config = STRICT

    env: str


class AgentAuth(BaseModel):
    """How Hotline authenticates to an agent's endpoint."""

    model_config = STRICT

    type: AuthType = "none"
    header: str = "Authorization"
    token: SecretStr | EnvRef | None = Field(
        None, description="Required unless type is none. A SecretStr once loaded."
    )
    # TODO(kubed-io/hotline#3): CFG-2, resolve an EnvRef at load; an unset or empty
    # variable fails the load naming it. A token is required unless type is none.


class HttpAgentConfig(AgentConfig):
    """An agent reached over HTTP: the base most backends' entries subclass."""

    url: str = Field(description="The agent's endpoint.")
    auth: AgentAuth = Field(default_factory=AgentAuth)
    timeout: float = Field(300, gt=0, description="Seconds per outbound exchange.")
    # TODO(kubed-io/hotline#3): CFG-3, a url with userinfo, no scheme or a non-HTTP
    # one fails the load: credentials go in auth.


@runtime_checkable
class BackendTask(Protocol):
    """The part of ``domain.TaskRecord`` a backend reads."""

    task_id: str
    backend_state: Mapping[str, Any]
    pending_inputs: Sequence[PendingInput]


class TurnResult(BaseModel):
    """What one backend exchange came to.

    ``backend_state`` is the whole new state, never a patch. Its keys are the
    backend's own but for ``cursor``, which the hub copies to the context record and
    hands back on that context's next task. ``forget_context`` tells the hub the
    backend no longer has the conversation.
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


# Called with the agent's text so far, by a backend that streams.
Progress = Callable[[str], Awaitable[None]]


class UnknownInputError(LookupError):
    """``answer`` was given an ``input_id`` the task has no pending input for."""


A = TypeVar("A", bound=AgentConfig)


class Backend(ABC, Generic[A]):
    """One kind of remote agent, spoken to in its own protocol (BCK-1).

    A failure the agent or the network caused is a ``TurnResult`` in ``failed`` with
    a ``status_message``, never an exception. The hub removes URL userinfo and the
    entry's secrets from every ``status_message`` before it is stored (BCK-15).
    """

    kind: ClassVar[str]
    """The ``kind`` an agent entry names, and this class's entry-point name."""

    config: ClassVar[type[AgentConfig]] = AgentConfig
    """The model an entry of this kind is validated as."""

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
        input_id: str,
        approve: bool,
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        """One answer to one pending input. A backend that never returns
        ``input_required`` leaves this as it is.

        Raises:
            UnknownInputError: ``input_id`` isn't pending on ``task``.
        """
        raise UnknownInputError(input_id)

    async def cancel(self, agent: A, task: BackendTask) -> None:
        """Best effort: stops what the backend can stop, and never raises (BCK-16).
        The hub has already marked the task cancelled."""
