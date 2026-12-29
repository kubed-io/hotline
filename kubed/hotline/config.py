"""Hotline's config sections, declared here and composed and loaded by kubed-mcp.

A keyed section belongs to the component that takes it (``Component.section``), which
is how it joins the config: nothing lists the sections in one place but ``main``.
The root section holds ``backends``, each entry typed by the installed backend its
``kind`` names (``backends.discover``), ``agents``, each naming one of them,
``notifiers``, each typed by the installed notifier its ``kind`` names, and
``catalogs``, the AI Catalogs Hotline reads (CFG-24).
Loading, precedence (flag > env > file > default), the schema and the boot line are
``kubed.mcp.load_config``'s.
The composed config also holds kubed-mcp's own ``server``, ``transport``,
``telemetry``, ``delivery``, ``logging``, ``store`` and ``redis``.

This module imports no FastMCP, so ``hotline schema`` loads none.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from kubed.mcp import Field as Item
from kubed.mcp import config
from pydantic import BaseModel, model_validator

from .backends import BACKENDS, STRICT, AgentEntry, discover, resolve
from .backends.catalog import CatalogEntry
from .notifiers import NOTIFIERS, discover_notifiers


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


def lasting(seconds: int) -> str:
    """``seconds`` as a caller reads it, in the largest unit that is whole: ``12
    hours``, ``7 days``, ``90 seconds``. A single day is ``24 hours``."""
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        count = seconds // size
        if seconds % size == 0 and count >= (2 if unit == "day" else 1):
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


@config("hub")
class HubSettings(BaseModel):
    """How long the hub keeps records, and how long a call waits for a turn (CFG-6)."""

    model_config = STRICT

    task_ttl: int = Item(
        86400,
        gt=0,
        doc="Seconds a task record is kept after its last write; an open mail task's "
        "is kept as long as its mail waits.",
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
        doc="Seconds an MCP tasks client is told to wait between polls of a send. One "
        "that waits for mail starts here, then is told a quarter of the time it has "
        "waited, up to 30.",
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
    max_running_turns: int = Item(
        20,
        gt=0,
        doc="The most backend exchanges a replica runs at once: a turn's send or "
        "answer, or a job's check.",
        env="HUB_MAX_RUNNING_TURNS",
        arg="--hub-max-running-turns",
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
# What an MCP task outlives a mail answer or a job by, so its result is read (CFG-5).
RESULT_KEPT = 3600
# kubed-mcp's own default TTL, the least an MCP task lives.
TTL_FLOOR = 900


def execution_ttl(
    hub: HubSettings, mail: MailSettings, job_timeouts: Iterable[float]
) -> int:
    """An MCP task's TTL, kubed-mcp's ``execution_ttl`` (CFG-5): the longest answer a
    held send can wait for, and ``RESULT_KEPT`` past a mail answer or a job, never
    under ``TTL_FLOOR``, in whole seconds."""
    return max(turn_ttl(hub, job_timeouts), mail.open_for + RESULT_KEPT)


def turn_ttl(hub: HubSettings, job_timeouts: Iterable[float]) -> int:
    """``execution_ttl`` with no mail: what a configured agent's turn needs, which
    ``hub.task_ttl`` must cover (CFG-5). Mail keeps its own records (MAIL-27)."""
    longest = max(
        TTL_FLOOR,
        hub.input_timeout + PARK_MARGIN,
        *(timeout + RESULT_KEPT for timeout in job_timeouts),
    )
    return math.ceil(longest)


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
        doc=(
            "The base URL the cards and the catalog advertise; the request's own "
            "when unset."
        ),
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

    @model_validator(mode="after")
    def _public_url_is_absolute(self) -> A2ASettings:
        """CFG-7: an empty one is unset. A parse error, the port's too, quotes the
        value, so every one is the same fixed text (CFG-1)."""
        if not self.public_url:
            return self
        try:
            parts = urlsplit(self.public_url)
            parts.port  # noqa: B018 - a bad port raises only when read
        except ValueError:
            parts = None
        if parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(
                "a2a.public_url must be an absolute http:// or https:// URL with a host"
            )
        return self


def public_base(settings: A2ASettings, own: str) -> str:
    """The server's base URL as a client reaches it: ``a2a.public_url``, else ``own``
    (the request's), without a trailing slash (A2A-2, MCP-43)."""
    return (settings.public_url or own).rstrip("/")


@config("mail")
class MailSettings(BaseModel):
    """How long mail waits to be read, then to be answered, and an inbox for a reader
    (CFG-20). ``answer_timeout`` alone is enough: every lifetime below follows it."""

    model_config = STRICT

    answer_timeout: int = Item(
        43200,
        gt=0,
        doc="Seconds mail waits to be read, then again to be answered once it is read, "
        "before its task fails.",
        env="MAIL_ANSWER_TIMEOUT",
        arg="--mail-answer-timeout",
    )
    inbox_ttl: int = Item(
        604800,
        gt=0,
        doc="Seconds an inbox is kept after its last read or mail, with what it holds; "
        "never less than its mail waits.",
        env="MAIL_INBOX_TTL",
        arg="--mail-inbox-ttl",
    )

    @property
    def open_for(self) -> int:
        """The longest a mail task is open: its wait to be read, then to be answered
        (MAIL-27)."""
        return 2 * self.answer_timeout

    @property
    def record_ttl(self) -> int:
        """Seconds an open mail task's record needs after a write, for its ``expire:``
        timer to end it even when no server ran at its time (MAIL-16)."""
        return self.answer_timeout + RESULT_KEPT

    @property
    def inbox_kept(self) -> int:
        """Seconds an inbox and its box are kept: ``inbox_ttl``, or as long as the
        mail in it waits when that is longer."""
        return max(self.inbox_ttl, self.answer_timeout)


def _backend_entry() -> Any:
    """What one entry of ``backends`` is: the ``config`` of whichever installed
    backend its ``kind`` names, so each kind's own fields are validated and in the
    schema. Hotline's checks run first, so a bad entry fails with their message."""
    discover()
    return BACKENDS.union("config", discriminator="kind")


BackendEntry = _backend_entry()


def _notifier_entry() -> Any:
    """What one entry of ``notifiers`` is: the ``config`` of whichever installed
    notifier its ``kind`` names (CFG-19), as for ``backends``."""
    discover_notifiers()
    return NOTIFIERS.union("config", discriminator="kind")


NotifierEntry = _notifier_entry()


@config()
class HotlineConfig(BaseModel):
    """The root section: the connections, the agents this hub fronts, the
    notifiers, and the catalogs it reads."""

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
    notifiers: list[NotifierEntry] = Item(
        default_factory=list,
        doc="Who is told that mail waits in an inbox nobody reads, as a YAML list or a "
        "JSON array. An entry's kind names an installed notifier, which adds its own "
        "fields; its addresses are the names it covers.",
        env="HOTLINE_NOTIFIERS",
        arg="--notifiers",
    )
    catalogs: list[CatalogEntry] = Item(
        default_factory=list,
        doc="The AI Catalogs Hotline reads, as a YAML list or a JSON array. Each "
        "catalog's agents are in the namespace of its name, carried by its a2a "
        "backend.",
        env="HOTLINE_CATALOGS",
        arg="--catalogs",
    )

    @model_validator(mode="after")
    def _entries_hold_together(self) -> HotlineConfig:
        """CFG-9's unique names, CFG-8's known backend, and every agent resolved on
        its backend (BCK-27), so a bad agent fails the load naming it. No ``params``
        reference is read (CFG-21)."""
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
            resolve(agent, backends[agent.backend], read=False)
        return self

    @model_validator(mode="after")
    def _notifiers_cover_no_configured_agent(self) -> HotlineConfig:
        """MAIL-41: an exact item of a notifier's ``addresses`` never names a
        configured agent, enabled or not and whatever its ``tenants``; a glob passes
        over one. Names the entry and the item by position, never the text."""
        agents = {f"{agent.namespace}/{agent.name}" for agent in self.agents}
        for index, notifier in enumerate(self.notifiers):
            for item in notifier.selection.items or ():
                if item.exact in agents:
                    raise ValueError(
                        f"notifiers[{index}].addresses item {item.position} names a "
                        "configured agent"
                    )
        return self

    @model_validator(mode="after")
    def _catalogs_hold_together(self) -> HotlineConfig:
        """CFG-24, MAIL-42: a catalog's name is its own namespace, which no other
        catalog, no configured agent and no exact item of a notifier's ``addresses``
        takes, and never ``default``; its ``backend`` is an ``a2a`` entry whose
        ``card_url`` is ``"{card}"``. Names the entry by position, never a value."""
        backends = {backend.name: backend for backend in self.backends}
        namespaces = {agent.namespace for agent in self.agents}
        named: dict[str, int] = {}
        for index, catalog in enumerate(self.catalogs):
            if catalog.name in named:
                raise ValueError(
                    f"catalogs[{index}] has the name of catalogs[{named[catalog.name]}]"
                )
            named[catalog.name] = index
            if catalog.name == "default":
                raise ValueError(f"catalogs[{index}] can't be named default")
            if catalog.name in namespaces:
                raise ValueError(
                    f"catalogs[{index}] is named for the namespace of a configured "
                    "agent"
                )
            for at, notifier in enumerate(self.notifiers):
                for item in notifier.selection.items or ():
                    exact = item.exact
                    if exact is not None and address(exact)[0] == catalog.name:
                        raise ValueError(
                            f"notifiers[{at}].addresses item {item.position} names an "
                            f"address in the namespace of catalogs[{index}]"
                        )
            backend = backends.get(catalog.backend)
            if backend is None:
                raise ValueError(f"catalogs[{index}].backend names no backends entry")
            if backend.kind != "a2a":
                raise ValueError(
                    f"catalogs[{index}].backend names a backend whose kind is not a2a"
                )
            if backend.card_url != "{card}":
                raise ValueError(
                    f'catalogs[{index}].backend\'s card_url must be "{{card}}"'
                )
        return self

    @model_validator(mode="after")
    def _listener_follows_oidc(self) -> HotlineConfig:
        """CFG-19, MAIL-26: with ``oidc.issuer`` set every notifier names its
        ``listener``; without it every caller is the listener, so none does. ``oidc``
        is a field only on the composed config. Names the entry by position, never a
        value."""
        oidc = getattr(getattr(self, "oidc", None), "issuer", None) is not None
        for index, notifier in enumerate(self.notifiers):
            if oidc and notifier.listener is None:
                raise ValueError(
                    f"notifiers[{index}].listener is required while oidc.issuer is set"
                )
            if not oidc and notifier.listener is not None:
                raise ValueError(
                    f"notifiers[{index}].listener is set but oidc.issuer is not: "
                    "without OIDC every caller is the listener"
                )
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
    def _job_timeout_is_under_task_ttl(self) -> HotlineConfig:
        """CFG-15: ``hub`` is a field only on the composed config. A task must outlive
        every agent's job, its own limit or its backend's; the text names the settings,
        never a value."""
        hub = getattr(self, "hub", None)
        if hub is None:
            return self
        for timeout in job_timeouts(self):
            if hub.task_ttl <= timeout:
                raise ValueError("hub.task_ttl must be greater than every job_timeout")
        return self

    @model_validator(mode="after")
    def _task_ttl_covers_a_turn(self) -> HotlineConfig:
        """CFG-5: a turn's task record must outlast the MCP task that waits on it.
        Mail is not checked: its records are kept as long as it waits (CFG-20).
        ``hub`` is a field only on the composed config."""
        hub = getattr(self, "hub", None)
        if hub is not None and hub.task_ttl < turn_ttl(hub, job_timeouts(self)):
            raise ValueError(
                "hub.task_ttl must be at least the MCP task's execution_ttl, "
                "from hub.input_timeout and every job_timeout"
            )
        return self


def job_timeouts(config: HotlineConfig) -> list[float]:
    """The ``job_timeout`` of every agent there is or may be (CFG-15): each configured
    agent's, resolved with no ``params`` reference read (CFG-21), and each catalog's
    ``backend`` entry's, since a live agent sets none of its own."""
    backends = {backend.name: backend for backend in config.backends}
    return [
        *(
            resolve(agent, backends[agent.backend], read=False).job_timeout
            for agent in config.agents
        ),
        *(backends[catalog.backend].job_timeout for catalog in config.catalogs),
    ]
