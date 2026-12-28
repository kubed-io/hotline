"""Each configured agent resolved on its backend, by the agent's address: what the hub
talks to."""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from kubed.mcp import ConfigError
from pydantic import SecretStr, ValidationError

from ..domain import AgentCapabilities
from .base import (
    PLACEHOLDER,
    WHOLE,
    AgentEntry,
    Answer,
    Backend,
    BackendConfig,
    BackendTask,
    NoCredential,
    Progress,
    TurnResult,
)
from .discovery import discover
from .live import LiveAgent, LiveSources, entry_of
from .outbound import Origin

log = logging.getLogger(__name__)

# Builds a backend class. The component passes the container's own resolver, so a
# backend is built once, with what its __init__ asks for.
Build = Callable[[type[Backend]], Awaitable[Backend]]

# What a ``params`` reference fills its placeholder with when it isn't read (CFG-21).
UNREAD = "unread"
# What it fills a whole-URL placeholder with instead: a valid URL (CFG-3, BCK-27).
UNREAD_URL = "https://unread.invalid/"


class UnreadParam(Exception):
    """A ``params`` value whose reference found nothing (CFG-21). Its text names the
    agent and the key, never the reference: the read's own error is never chained."""

    def __init__(self, agent: str, key: str) -> None:
        super().__init__(f"agent {agent}: params key {key} could not be read")
        self.agent = agent
        self.key = key


def _value(entry: AgentEntry, key: str, value: str | SecretStr, read: bool) -> str:
    """The text ``value`` fills its placeholder with: a literal as written, a
    reference read, or ``UNREAD`` when ``read`` is False."""
    if not isinstance(value, SecretStr):
        return value
    if not read:
        return UNREAD
    try:
        return value.get_secret_value()
    except ConfigError:
        # Its text names the reference: none of it goes on.
        raise UnreadParam(entry.name, key) from None


def resolve(
    entry: AgentEntry,
    backend: BackendConfig,
    kinds: Mapping[str, type[Backend]] | None = None,
    *,
    read: bool = True,
    origins: tuple[Origin, ...] | None = None,
    networks: tuple[str, ...] | None = None,
) -> BackendConfig:
    """The agent ``entry`` on ``backend``: one value of the backend's own model
    (BCK-27).

    The agent's per-agent settings go over the backend entry's, every placeholder of
    its URL fields is filled from ``params``, then the agent's ``name`` and
    ``namespace`` (CFG-16), and it carries the agent's ``name``, ``title`` and
    ``namespace``. ``backend`` itself is left as it is.

    A live agent is given its source's ``origins`` (BCK-36) and ``networks``
    (BCK-37); a configured one has neither.

    With ``read`` False, as at load, a ``params`` reference is never read: it fills
    its placeholder with ``UNREAD``, or a URL field that is that one placeholder with
    ``UNREAD_URL`` (CFG-3), and every check still runs (CFG-21).

    Raises:
        UnreadParam: with ``read``, a ``params`` reference that found nothing.
        ValueError: a setting the kind doesn't list in ``agent_fields``, a
            placeholder with no value, a ``params`` key no placeholder uses, or a
            resolved value its model refuses. Names the agent, never a value.
    """
    kind = (discover() if kinds is None else kinds)[backend.kind]
    extras: dict[str, Any] = dict(entry.settings)
    for key in extras:
        if key not in kind.agent_fields:
            raise ValueError(
                f"agent {entry.name}: {key} is not a per-agent setting of "
                f"{backend.kind}"
            )
    params = {
        key: _value(entry, key, value, read) for key, value in entry.params.items()
    }
    values = {"name": entry.name, "namespace": entry.namespace, **params}
    data: dict[str, Any] = {
        **dict(backend),
        **extras,
        "name": entry.name,
        "title": entry.title,
        "namespace": entry.namespace,
        "backend": backend.name,
    }
    if origins is not None:
        data["origins"] = origins
    if networks is not None:
        data["networks"] = networks

    used: set[str] = set()

    def fill(match: re.Match[str]) -> str:
        key = match[1]
        if key not in values:
            raise ValueError(f"agent {entry.name}: placeholder {{{key}}} has no value")
        used.add(key)
        return values[key]

    for field in type(backend).url_fields:
        text = data.get(field)
        if not isinstance(text, str):
            continue
        whole = WHOLE.match(text)
        if (
            whole is not None
            and not read
            and isinstance(entry.params.get(whole[1]), SecretStr)
        ):
            used.add(whole[1])
            data[field] = UNREAD_URL
        else:
            data[field] = PLACEHOLDER.sub(fill, text)
    for key in entry.params:
        if key not in used:
            raise ValueError(
                f"agent {entry.name}: params key {key} is used by no placeholder"
            )
    try:
        return type(backend).model_validate(data, context={"resolving": True})
    except ValidationError as exc:
        problems = "; ".join(_problem(error) for error in exc.errors())
        raise ValueError(f"agent {entry.name}: {problems}") from None


def _problem(error: Any) -> str:
    """One validation error as ``<loc> <msg>``, or ``<msg>`` when it has no location.
    A validator's own ``ValueError`` loses pydantic's ``Value error, `` prefix."""
    message = str(error["msg"]).removeprefix("Value error, ")
    where = ".".join(map(str, error["loc"]))
    return f"{where} {message}" if where else message


@dataclass(frozen=True)
class Line:
    """One agent and the backend that reaches it: ``Backend``'s methods, with the
    agent already given.

    ``agent`` is the resolved config every call is handed; ``entry`` is the agent's
    own entry, with its card fields."""

    agent: BackendConfig
    entry: AgentEntry
    backend: Backend

    @property
    def capabilities(self) -> AgentCapabilities:
        return self.backend.capabilities

    async def send(
        self, task: BackendTask, text: str, *, progress: Progress | None = None
    ) -> TurnResult:
        return await self.backend.send(self.agent, task, text, progress=progress)

    async def answer(
        self,
        task: BackendTask,
        answers: Mapping[str, Answer],
        reason: str | None,
        *,
        progress: Progress | None = None,
    ) -> TurnResult:
        return await self.backend.answer(
            self.agent, task, answers, reason, progress=progress
        )

    async def cancel(self, task: BackendTask) -> None:
        await self.backend.cancel(self.agent, task)

    async def check(
        self, task: BackendTask, payload: Mapping[str, Any] | None = None
    ) -> TurnResult:
        return await self.backend.check(self.agent, task, payload)


class BackendRegistry:
    """The configured agents, each resolved on its backend entry (BCK-27), with the
    backend class that entry's ``kind`` names. Looked up by namespace and name.

    Built once, as the server starts: each ``params`` reference is read here. An
    agent whose value isn't read, or leaves a URL that is refused, keeps its entry
    with no resolved config, and is offline until a restart (CFG-23).

    Beside them it keeps one live set of agents for each source (BCK-39), swapped
    whole by ``replace_live``; a lookup finds a live agent as a configured one.

    A backend is built on the first use of an agent of its kind, so a kind nobody
    configured is never built.
    """

    def __init__(
        self,
        backends: Sequence[BackendConfig],
        agents: Sequence[AgentEntry],
        kinds: Mapping[str, type[Backend]],
        build: Build,
        sources: LiveSources | None = None,
    ) -> None:
        named = {backend.name: backend for backend in backends}
        self._backends = named
        self._agents: dict[tuple[str, str], tuple[AgentEntry, BackendConfig | None]] = {
            (agent.namespace, agent.name): _resolved(agent, named, kinds)
            for agent in agents
        }
        for source in sources or ():
            if any(namespace == source.namespace for namespace, _ in self._agents):
                raise ValueError(
                    f"source {source.name} claims the namespace {source.namespace}, "
                    "which a configured agent is in"
                )
        self._kinds = kinds
        self._build = build
        self._sources = sources or LiveSources()
        self._claimed = self._sources.namespaces
        self._live: dict[
            str, dict[tuple[str, str], tuple[AgentEntry, BackendConfig]]
        ] = {source.name: {} for source in self._sources}
        self._given: dict[str, tuple[LiveAgent, ...]] = {}

    @property
    def agents(self) -> tuple[AgentEntry, ...]:
        """Every configured agent's entry, in config order."""
        return tuple(entry for entry, _ in self._agents.values())

    @property
    def claimed(self) -> frozenset[str]:
        """The namespaces the sources claim (BCK-39)."""
        return self._claimed

    def has_no_inbox(self, address: str) -> bool:
        """Whether ``address``, a plain ``<namespace>/<name>``, is a configured
        agent's or in a claimed namespace: no inbox takes it (MAIL-42)."""
        namespace, _, name = address.partition("/")
        return (namespace, name) in self._agents or namespace in self._claimed

    def agents_in(self, tenant: str) -> tuple[AgentEntry, ...]:
        """The agents that live in ``tenant`` (TNT-5): those that list it, and those
        that list none, which are in every tenant. The configured ones come first, in
        config order, then each source's live agents, in source order and set
        order."""
        live = (entry for agents in self._live.values() for entry, _ in agents.values())
        return tuple(
            entry
            for entry in (*self.agents, *live)
            if entry.tenants is None or tenant in entry.tenants
        )

    def replace_live(self, source: str, agents: Sequence[LiveAgent]) -> None:
        """Swaps ``source``'s live set for ``agents`` whole (BCK-39). A set equal to
        the last one is left as it is, and logs nothing again. An agent on an unknown
        backend, or one that doesn't resolve, is left out, with a WARNING naming the
        source and the agent and never a value. One the source's ``selection`` doesn't
        take is left out too: a stored set may be from before the config changed.

        Raises:
            KeyError: an undeclared source.
        """
        declared = self._sources.named(source)
        given = tuple(agents)
        if self._given.get(source) == given:
            return
        kept: dict[tuple[str, str], tuple[AgentEntry, BackendConfig]] = {}
        for agent in given:
            if not declared.selection.matches(declared.namespace, agent.name):
                continue
            entry = entry_of(declared, agent)
            backend = self._backends.get(agent.backend)
            try:
                if backend is None:
                    raise ValueError
                config = resolve(
                    entry,
                    backend,
                    self._kinds,
                    origins=declared.origins,
                    networks=declared.networks,
                )
            except ValueError:
                log.warning(
                    "source %s: agent %s is left out: its backend is unknown or its "
                    "params don't resolve",
                    source,
                    agent.name,
                )
                continue
            kept[(entry.namespace, entry.name)] = (entry, config)
        self._live[source] = kept
        self._given[source] = given

    def _find(
        self, name: str, namespace: str
    ) -> tuple[AgentEntry, BackendConfig | None]:
        """The agent's entry and resolved config, configured first, then live.
        ``KeyError``."""
        key = (namespace, name)
        if key in self._agents:
            return self._agents[key]
        for agents in self._live.values():
            if key in agents:
                return agents[key]
        raise KeyError(key)

    def kind(self, name: str, namespace: str = "default") -> type[Backend]:
        """The backend class of the agent at ``namespace``/``name``, unbuilt, read
        from its backends entry, so an unresolved agent has one too. ``KeyError``."""
        entry, _ = self._find(name, namespace)
        return self._kinds[self._backends[entry.backend].kind]

    def is_resolved(self, name: str, namespace: str = "default") -> bool:
        """Whether the agent has a resolved config: False for one whose ``params``
        weren't read, or left a URL that is refused (CFG-23). ``KeyError``."""
        return self._find(name, namespace)[1] is not None

    def resolved(self, name: str, namespace: str = "default") -> BackendConfig:
        """The agent's resolved config (BCK-27). Builds nothing.

        Raises:
            KeyError: an unknown agent.
            NoCredential: an unresolved agent (CFG-23).
        """
        resolved = self._find(name, namespace)[1]
        if resolved is None:
            raise NoCredential from None
        return resolved

    def entry(self, name: str) -> tuple[BackendConfig, type[Backend]]:
        """The backends entry named ``name`` and its kind's class, unbuilt (BCK-1).
        ``KeyError`` for an unknown name."""
        backend = self._backends[name]
        return backend, self._kinds[backend.kind]

    async def built(self, kind: str) -> Backend:
        """The backend of ``kind``, built once as ``line`` builds it. ``KeyError``
        for a kind no backends entry names: it is never built."""
        if all(backend.kind != kind for backend in self._backends.values()):
            raise KeyError(kind)
        return await self._build(self._kinds[kind])

    async def line(self, name: str, namespace: str = "default") -> Line:
        """The agent at ``namespace``/``name`` and its backend, built.

        Raises:
            KeyError: an unknown agent.
            NoCredential: an unresolved agent (CFG-23): nothing is built.
        """
        entry, _ = self._find(name, namespace)
        resolved = self.resolved(name, namespace)
        return Line(resolved, entry, await self._build(self._kinds[resolved.kind]))


def _read(entry: AgentEntry) -> AgentEntry:
    """``entry`` with each ``params`` reference read now, kept as a plain
    ``SecretStr``: what fills the URL is what redaction takes out (BCK-15), however
    the reference changes later, and it is never read again (CFG-21).

    Raises:
        UnreadParam: a reference that found nothing.
    """
    params = {
        key: SecretStr(_value(entry, key, value, True))
        if isinstance(value, SecretStr)
        else value
        for key, value in entry.params.items()
    }
    return entry.model_copy(update={"params": params})


def _resolved(
    agent: AgentEntry,
    backends: Mapping[str, BackendConfig],
    kinds: Mapping[str, type[Backend]],
) -> tuple[AgentEntry, BackendConfig | None]:
    """``agent`` with its ``params`` read (``_read``) and resolved on its backend
    (BCK-27), or ``agent`` as given and None when a value isn't read or leaves a URL
    that is refused: the agent is then offline until a restart (CFG-23). The WARNING
    names the agent and the key, never a value, the reference, or ``resolve``'s own
    message."""
    where = f"{agent.namespace}/{agent.name}"
    try:
        read = _read(agent)
        return read, resolve(read, backends[agent.backend], kinds)
    except UnreadParam as unread:
        log.warning(
            "agent %s: params key %s could not be read; it is offline until a restart",
            where,
            unread.key,
        )
    except ValueError:
        # Its message may quote the read value's URL problem: none of it goes on.
        log.warning(
            "agent %s: its params leave a URL that is refused; it is offline until "
            "a restart",
            where,
        )
    return agent, None
