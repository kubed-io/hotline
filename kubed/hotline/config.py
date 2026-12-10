"""Hotline's config sections, declared here and composed and loaded by kubed-mcp.

A keyed section belongs to the component that takes it (``Component.section``), which
is how it joins the config: nothing lists the sections in one place but ``main``.
The root section holds ``backends``, each entry typed by the installed backend its
``kind`` names (``backends.discover``), and ``agents``, each naming one of them.
Loading, precedence (flag > env > file > default), the schema and the boot line are
``kubed.mcp.load_config``'s.
The composed config also holds kubed-mcp's own ``server``, ``transport``,
``telemetry``, ``delivery``, ``logging``, ``store`` and ``redis``.

This module imports no FastMCP, so ``hotline schema`` loads none.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from kubed.mcp import Field as Item
from kubed.mcp import config
from pydantic import AfterValidator, BaseModel, Field, model_validator

from .backends import BACKENDS, STRICT, AgentEntry, discover, resolve
from .backends.base import PLACEHOLDER, SLUG, AgentAuth, AgentUrl


def address(value: str) -> tuple[str, str]:
    """``(namespace, name)`` of an address, split on the last ``/``; a bare name is
    in ``default`` (MAIL-2)."""
    namespace, slash, name = value.rpartition("/")
    return (namespace if slash else "default", name)


def canonical(value: str) -> str:
    """An address as ``namespace/name``, the form a key and a comparison use."""
    return "/".join(address(value))


def display(namespace: str, name: str) -> str:
    """An address as a caller reads it: the bare name in ``default``."""
    return name if namespace == "default" else f"{namespace}/{name}"


@config("hub")
class HubSettings(BaseModel):
    """How long the hub keeps records, and how long a call waits for a turn (CFG-6)."""

    model_config = STRICT

    task_ttl: int = Item(
        86400,
        gt=0,
        doc="Seconds a task record is kept after its last write.",
        env="HUB_TASK_TTL",
        arg="--hub-task-ttl",
    )
    context_ttl: int = Item(
        604800,
        gt=0,
        doc="Seconds a conversation is kept after its last turn.",
        env="HUB_CONTEXT_TTL",
        arg="--hub-context-ttl",
    )
    poll_interval: float = Item(
        1.0,
        gt=0,
        doc="Seconds an MCP tasks client is told to wait between polls.",
        env="HUB_POLL_INTERVAL",
        arg="--hub-poll-interval",
    )
    default_wait: float = Item(
        30.0,
        ge=0,
        doc="Seconds send_message waits for a turn when wait_seconds isn't given.",
        env="HUB_DEFAULT_WAIT",
        arg="--hub-default-wait",
    )
    max_wait: float = Item(
        90.0,
        ge=0,
        doc="The most a caller's wait_seconds is honoured for.",
        env="HUB_MAX_WAIT",
        arg="--hub-max-wait",
    )
    input_timeout: int = Item(
        1800,
        gt=0,
        le=3000,
        doc="Seconds a task waits in input_required for an answer before it fails; "
        "under task_ttl.",
        env="HUB_INPUT_TIMEOUT",
        arg="--hub-input-timeout",
    )

    @model_validator(mode="after")
    def _max_wait_covers_default_wait(self) -> HubSettings:
        if self.max_wait < self.default_wait:
            raise ValueError("max_wait must be at least default_wait")
        return self

    @model_validator(mode="after")
    def _task_ttl_outlives_input_timeout(self) -> HubSettings:
        if self.task_ttl <= self.input_timeout:
            raise ValueError("task_ttl must be greater than input_timeout")
        return self


# What an MCP task outlives its input timeout by (STA-16): its park index's margin too.
PARK_MARGIN = 300


def execution_ttl(hub: HubSettings) -> float:
    """An MCP task's TTL, kubed-mcp's ``execution_ttl`` (CFG-5): kubed-mcp's default of
    900 seconds, or longer, so a task parked at an input outlives ``input_timeout``."""
    return max(900, hub.input_timeout + PARK_MARGIN)


@config("a2a")
class A2ASettings(BaseModel):
    """The A2A front door (CFG-7)."""

    model_config = STRICT

    enabled: bool = Item(
        True,
        doc="Serve the Agent Cards and the A2A JSON-RPC endpoints.",
        env="A2A_ENABLED",
        arg="--a2a-enabled",
    )
    public_url: str | None = Item(
        None,
        doc="The base URL a card advertises; the request's own when unset.",
        env="A2A_PUBLIC_URL",
        arg="--a2a-public-url",
    )
    default_agent: str | None = Item(
        None,
        doc="The agent /a2a and the root card serve, as namespace/name (a bare name is "
        "in default); the sole agent when unset.",
        env="A2A_DEFAULT_AGENT",
        arg="--a2a-default-agent",
    )


def _no_placeholder(value: str) -> str:
    """No ``{placeholder}``: a wake has no agent to fill one."""
    if PLACEHOLDER.search(value):
        raise ValueError("must not hold a placeholder")
    return value


class WakeWebhook(BaseModel):
    """Where Hotline POSTs a wake (CFG-13, MAIL-10)."""

    model_config = STRICT

    url: Annotated[AgentUrl, AfterValidator(_no_placeholder)] = Field(
        description="The endpoint a wake is POSTed to: an http or https URL."
    )
    auth: AgentAuth = Field(default_factory=AgentAuth)
    timeout: float = Field(10, gt=0, description="Seconds the POST may take.")


class WakeSettings(BaseModel):
    """How a namespace wakes an absent member (CFG-13)."""

    model_config = STRICT

    stuck_after: int = Field(
        900,
        gt=0,
        description="Seconds a wake may go unclaimed before the box is stuck.",
    )
    max_attempts: int = Field(
        5, gt=0, description="Wakes sent for one box before mail stops redriving it."
    )
    webhook: WakeWebhook | None = Field(
        None, description="A URL to POST each wake to; none means the bus alone."
    )


class NamespaceEntry(BaseModel):
    """One listed namespace of ``members.namespaces``."""

    model_config = STRICT

    name: str = Field(pattern=SLUG, description="The namespace's name, a slug.")
    mailbox: Literal["registered", "open"] = Field(
        "registered",
        description="Whose name has a mailbox: a registered member's only, or any "
        "well-formed name's (open).",
    )
    wake: WakeSettings = Field(
        default_factory=WakeSettings,
        description="How mail to an absent member wakes it.",
    )


@config("members")
class MembersSettings(BaseModel):
    """How long a member's presence and records live (CFG-13)."""

    # The rest of CFG-13 (bus_ingress) lands in #17, when it reads it.

    model_config = STRICT

    ttl: int = Item(
        300,
        gt=0,
        doc="Seconds a member's presence lasts after its last heartbeat.",
        env="MEMBERS_TTL",
        arg="--members-ttl",
    )
    join_ttl: int = Item(
        3600,
        gt=0,
        doc="Seconds a joined member stays present after it joins, before a heartbeat.",
        env="MEMBERS_JOIN_TTL",
        arg="--members-join-ttl",
    )
    answer_timeout: int = Item(
        3600,
        gt=0,
        doc="Seconds a mail task waits for an answer before it fails; less than "
        "hub.task_ttl.",
        env="MEMBERS_ANSWER_TIMEOUT",
        arg="--members-answer-timeout",
    )
    record_ttl: int = Item(
        604800,
        gt=0,
        doc="Seconds a member's record lives after its last write: an idle open chat "
        "stays addressable this long.",
        env="MEMBERS_RECORD_TTL",
        arg="--members-record-ttl",
    )
    message_ttl: int | None = Item(
        None,
        gt=0,
        doc="Seconds a message waits in a member's inbox, whatever became of its task; "
        "unset, record_ttl.",
        env="MEMBERS_MESSAGE_TTL",
        arg="--members-message-ttl",
    )
    namespaces: list[NamespaceEntry] = Item(
        default_factory=list,
        doc="The listed namespaces, as a YAML list or a JSON array.",
        env="MEMBERS_NAMESPACES",
        arg="--members-namespaces",
    )

    @model_validator(mode="after")
    def _a_record_outlives_its_presence(self) -> MembersSettings:
        if self.record_ttl < max(self.ttl, self.join_ttl):
            raise ValueError("record_ttl must be at least ttl and join_ttl")
        return self

    @model_validator(mode="after")
    def _mail_never_outlives_the_record(self) -> MembersSettings:
        if self.message_ttl is not None and self.message_ttl > self.record_ttl:
            raise ValueError("message_ttl must be at most record_ttl")
        return self

    @model_validator(mode="after")
    def _namespace_names_are_unique(self) -> MembersSettings:
        seen: set[str] = set()
        for entry in self.namespaces:
            if entry.name in seen:
                raise ValueError(f"two namespaces are named {entry.name}")
            seen.add(entry.name)
        return self

    @property
    def mail_ttl(self) -> int:
        """Seconds a box, its wake and an open name's claim live: ``message_ttl``,
        else ``record_ttl``."""
        return self.record_ttl if self.message_ttl is None else self.message_ttl

    def wake_for(self, namespace: str) -> WakeSettings:
        """The listed entry's wake settings, else the defaults."""
        for entry in self.namespaces:
            if entry.name == namespace:
                return entry.wake
        return WakeSettings()


def _backend_entry() -> Any:
    """What one entry of ``backends`` is: the ``config`` of whichever installed
    backend its ``kind`` names, so each kind's own fields are validated and in the
    schema. Hotline's checks run first, so a bad entry fails with their message."""
    discover()
    return BACKENDS.union("config", discriminator="kind")


BackendEntry = _backend_entry()


@config()
class HotlineConfig(BaseModel):
    """The root section: the connections and the agents this hub fronts."""

    model_config = STRICT

    backends: list[BackendEntry] = Item(
        default_factory=list,
        doc="The named connections, as a YAML list or a JSON array. An entry's kind "
        "names an installed backend, which adds its own fields.",
        env="HOTLINE_BACKENDS",
        arg="--backends",
    )
    agents: list[AgentEntry] = Item(
        default_factory=list,
        doc="The configured agents, as a YAML list or a JSON array. Each names a "
        "backend, and its params fill that backend's {key} placeholders.",
        env="HOTLINE_AGENTS",
        arg="--agents",
    )

    @model_validator(mode="after")
    def _entries_hold_together(self) -> HotlineConfig:
        """CFG-9's unique names, CFG-8's known backend, and every agent resolved on
        its backend (BCK-27), so a bad agent fails the load naming it."""
        backends: dict[str, Any] = {}
        for backend in self.backends:
            if backend.name in backends:
                raise ValueError(f"two backends are named {backend.name}")
            backends[backend.name] = backend
        addresses: set[tuple[str, str]] = set()
        for agent in self.agents:
            address = (agent.namespace, agent.name)
            if address in addresses:
                raise ValueError(
                    f"two agents are named {agent.name} in namespace {agent.namespace}"
                )
            addresses.add(address)
        for agent in self.agents:
            if agent.backend not in backends:
                raise ValueError(
                    f"agent {agent.name} names backend {agent.backend}, which is not "
                    "configured"
                )
        for agent in self.agents:
            resolve(agent, backends[agent.backend])
        return self

    @model_validator(mode="after")
    def _default_agent_is_configured(self) -> HotlineConfig:
        """CFG-7: an ``a2a.default_agent`` must be an agent this config has. ``a2a``
        is a field only on the composed config, so a bare root has nothing to check."""
        wanted = getattr(getattr(self, "a2a", None), "default_agent", None)
        if wanted is not None and address(wanted) not in {
            (agent.namespace, agent.name) for agent in self.agents
        }:
            raise ValueError("a2a.default_agent names no configured agent")
        return self

    @model_validator(mode="after")
    def _answer_timeout_is_under_task_ttl(self) -> HotlineConfig:
        """CFG-13: both sections are fields only on the composed config. A task must
        outlive the wait for its answer."""
        members = getattr(self, "members", None)
        hub = getattr(self, "hub", None)
        if (
            members is not None
            and hub is not None
            and hub.task_ttl <= members.answer_timeout
        ):
            raise ValueError("hub.task_ttl must be greater than members.answer_timeout")
        return self
