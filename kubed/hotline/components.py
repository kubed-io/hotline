"""Hotline's components: every seam between Hotline and kubed-mcp, in one file.

A component names the config section it takes, registers with the server, and
reports its health. ``main.components()`` lists them, and that list is the whole
server: nothing else wires anything.

The rules these follow, for the next component:

- Its ``__init__`` does nothing. It is built at import, before any config is read.
- The top of this module imports no FastMCP, so ``hotline schema`` loads none. What
  a component registers is imported inside ``register``.
- ``register`` builds nothing. It gives the container a recipe by type, and the
  container builds on first use, hands each factory what its annotations name, and
  closes what it opened. So nothing is passed down by hand, and a test replaces any
  part with ``mcp.override(Type, fake)``.
- A front door (MCP, A2A, HTTP) holds no rule and no state. It calls the ``Hub``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kubed.mcp import Component
from pydantic import BaseModel

from .config import (
    A2ASettings,
    HotlineConfig,
    HubSettings,
    MailSettings,
    display,
    execution_ttl,
    job_timeouts,
    lasting,
)

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP

# The MCP task workers (CFG-5): a path A send held on mail, a queue or a job keeps one
# until it settles, so twenty such holds must leave room for another send's turn.
TASK_WORKERS = 256


class BackendsComponent(Component):
    """The configured connections and agents, and the installed backends that reach
    them.

    Takes the root section. Registers the backends' entry-point group, so the
    container builds each backend through ``Implementations[Backend]``, one HTTP
    client for all of them, and the ``BackendRegistry`` the hub reads agents through.
    The notifiers' group and the ``NotifierRegistry`` are the root section's too, and
    share the client.
    """

    section = HotlineConfig
    # The root section has no key, so this is what the agents report health under.
    name = "agents"
    # Set by ``register``: the ``BackendRegistry``'s one builder, and what it built.
    _registry: Callable[[], Awaitable[Any]] | None = None
    _built: list[Any] | None = None

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        import httpx2
        from kubed.mcp.entrypoints import Implementations

        from .backends import BACKENDS, Backend, BackendRegistry, discover
        from .backends.catalog import source_of
        from .backends.live import LiveSources

        kinds = discover()
        backends = tuple(getattr(section, "backends", ()))
        agents = tuple(getattr(section, "agents", ()))

        # An async context manager, so the container enters it and closes it with
        # the server. A lambda: the container evaluates a factory's annotations in
        # this module, where nothing imported inside register is a name. Redirects
        # are never followed (BCK-14): httpx2 strips only Authorization on a
        # cross-origin redirect, so a custom auth.header (Azure's api-key) would go.
        from .backends.outbound import NO_COOKIES, StrangerClient

        mcp.singleton(
            httpx2.AsyncClient,
            lambda: httpx2.AsyncClient(follow_redirects=False, cookies=NO_COOKIES),
        )
        # The one way to an address no config entry names (BCK-37), closed with the
        # server as the shared client is.
        mcp.singleton(StrangerClient, lambda: StrangerClient())
        # httpx2 logs each request's full URL at INFO, and kubed-mcp opens it at
        # DEBUG; an agent's query can carry a secret (CFG-16's `params`). httpcore2's
        # DEBUG traces show response headers. Held whatever `--log-levels` says.
        mcp.logs.hold("httpx2", "WARNING")
        mcp.logs.hold("httpcore2", "INFO")
        mcp.add_group(BACKENDS)

        # Never handed to the container as a factory, so its annotations are never
        # evaluated here. A test's mcp.override(TheBackend, fake) still wins.
        async def build(cls: type[Backend]) -> Backend:
            return await (await mcp.resolve(Implementations[Backend])).load(cls.kind)

        # Built once, by ``start`` or the first resolve, whichever runs first: the
        # two share this holder, so they share the instance, and the WARNINGs of an
        # unresolved agent (CFG-23) show as the server starts.
        built: list[BackendRegistry] = []

        # Each catalog is a source (BCK-39). The sources are the container's: a test
        # sets them with ``override``.
        catalogs = tuple(getattr(section, "catalogs", ()))
        mcp.singleton(
            LiveSources, lambda: LiveSources(tuple(source_of(c) for c in catalogs))
        )

        async def registry() -> BackendRegistry:
            if not built:
                sources = await mcp.resolve(LiveSources)
                if not built:
                    built.append(
                        BackendRegistry(backends, agents, kinds, build, sources)
                    )
            return built[0]

        self._registry, self._built = registry, built
        # Itself: it takes no parameter, and the container never reads a factory's
        # return annotation, a name this module doesn't have.
        mcp.singleton(BackendRegistry, registry)

        # The notifiers are the root section's too (MAIL-38), and share the client.
        from .notifiers import NOTIFIERS, Notifier, NotifierRegistry

        notifiers = tuple(getattr(section, "notifiers", ()))
        mcp.add_group(NOTIFIERS)

        async def notifier(kind: str) -> Notifier:
            return await (await mcp.resolve(Implementations[Notifier])).load(kind)

        async def notifier_registry() -> NotifierRegistry:
            claimed = (await mcp.resolve(LiveSources)).namespaces
            return NotifierRegistry(notifiers, notifier, claimed=claimed)

        mcp.singleton(NotifierRegistry, notifier_registry)

    async def start(self, section: BaseModel | None) -> None:
        """Builds the ``BackendRegistry``, which reads each ``params`` reference
        (CFG-21): an agent whose read fails is offline, and the server still starts
        (CFG-23)."""
        if self._registry is not None:
            await self._registry()

    def health(self, section: BaseModel | None) -> dict[str, Any]:
        """Each agent's kind, its backend's, and whether it takes messages (HTTP-1),
        keyed by its address: the bare name in ``default``, ``namespace/name``
        otherwise (MAIL-2). An agent is offline when disabled, or unresolved once the
        registry is built (CFG-23); before that, by ``enabled`` alone."""
        kinds = {
            backend.name: backend.kind for backend in getattr(section, "backends", ())
        }
        registry = self._built[0] if self._built else None

        def online(agent: Any) -> bool:
            return agent.enabled and (
                registry is None or registry.is_resolved(agent.name, agent.namespace)
            )

        return {
            display(agent.namespace, agent.name): {
                "kind": kinds[agent.backend],
                "status": "online" if online(agent) else "offline",
            }
            for agent in getattr(section, "agents", ())
        }


class MailComponent(Component):
    """Mail's lifetimes (CFG-20): its config section. ``Mail`` and ``TaskRecords``
    take it, and ``HubComponent`` registers them."""

    section = MailSettings


class HubComponent(Component):
    """The hub and what it keeps: the directory, the records, the turns.

    The ``Store``, ``Bus`` and ``Docket`` are kubed-mcp's: the store built-in's, and
    ``TasksComponent``'s, which resolves only while serving. So ``Turns`` is given a
    closure that resolves it on use, as ``BackendsComponent`` does for its backends.
    It starts after ``BackendsComponent``, so ``LiveAgents`` loads the live sets
    (STA-20) into a built registry before the server serves; then ``Catalogs`` arms
    each catalog's read (BCK-40).
    """

    section = HubSettings
    # Set by ``register``: resolve the one ``LiveAgents`` and the one ``Catalogs``;
    # one list per start not yet stopped, of what that start started.
    _live: Callable[[], Awaitable[Any]] | None = None
    _catalogs: Callable[[], Awaitable[Any]] | None = None
    _started: list[list[Any]] | None = None

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        import httpx2
        from kubed.mcp.tasks import Docket

        from .hub import (
            Addresses,
            Catalogs,
            Directory,
            Hub,
            Inboxes,
            InboxRecords,
            InputTimers,
            Jobs,
            Listening,
            LiveAgents,
            LiveRecords,
            Mail,
            MailTimers,
            Notifications,
            NotificationTimers,
            TaskRecords,
            Turns,
        )

        mcp.singleton(TaskRecords)
        mcp.singleton(InboxRecords)
        mcp.singleton(LiveRecords)
        mcp.singleton(Addresses)
        mcp.singleton(Inboxes)
        mcp.singleton(Turns, lambda: Turns(lambda: mcp.resolve(Docket)))
        mcp.singleton(MailTimers, lambda: MailTimers(lambda: mcp.resolve(Docket)))
        mcp.singleton(
            NotificationTimers, lambda: NotificationTimers(lambda: mcp.resolve(Docket))
        )
        mcp.singleton(InputTimers, lambda: InputTimers(lambda: mcp.resolve(Docket)))
        mcp.singleton(Jobs, lambda: Jobs(lambda: mcp.resolve(Docket)))
        mcp.singleton(Notifications)
        mcp.singleton(Mail)
        mcp.singleton(Listening)
        mcp.singleton(Directory)
        mcp.singleton(Hub)
        mcp.singleton(LiveAgents)

        # Resolved by hand, as ``BackendRegistry`` is: its Docket is a closure, which
        # the container can't build.
        async def catalogs() -> Catalogs:
            return Catalogs(
                await mcp.resolve(httpx2.AsyncClient),
                await mcp.resolve(LiveRecords),
                await mcp.resolve(HotlineConfig),
                lambda: mcp.resolve(Docket),
            )

        mcp.singleton(Catalogs, catalogs)

        async def live() -> LiveAgents:
            return await mcp.resolve(LiveAgents)

        async def read() -> Catalogs:
            return await mcp.resolve(Catalogs)

        self._live, self._catalogs, self._started = live, read, []

    async def start(self, section: BaseModel | None) -> None:
        """Loads every live set, then follows them (STA-20); then arms the catalogs'
        reads (BCK-40), which never wait on a catalog."""
        if self._live is None or self._catalogs is None or self._started is None:
            return
        started: list[Any] = []
        self._started.append(started)
        for part in (self._live, self._catalogs):
            running = await part()
            await running.start()
            started.append(running)

    async def stop(self) -> None:
        """Stops what ``start`` started, the catalogs first, and builds nothing."""
        if self._started:
            for running in reversed(self._started.pop()):
                await running.stop()


def says_how_long(answer_timeout: int) -> Callable[[Any, str], str]:
    """A rewriter (``mcp.add_rewriter``) that writes the configured
    ``mail.answer_timeout`` in Hotline's own skills (MCP-21), whose files say the
    default's, so they read right on disk too."""
    default = lasting(MailSettings.model_fields["answer_timeout"].default)
    waits = lasting(answer_timeout)

    def rewrite(site: Any, text: str) -> str:
        if site.kind != "skill" or site.plugin.name != "hotline":
            return text
        return text.replace(default, waits)

    return rewrite


def plugin_path() -> Path:
    """The plugin folder: beside this module in a wheel, where pyproject maps it, else
    at the root of a source checkout, which an editable install runs from."""
    package = Path(__file__).parent
    packaged = package / "plugin"
    return packaged if packaged.is_dir() else package.parents[1] / "plugin"


class McpComponent(Component):
    """The MCP front door: the tools, the ``a2a://`` library, the hotline skill, and
    what a caller is shown and may call, an agent's own tool included.

    The skill is a plugin, the folder of ``plugin_path`` (MCP-21), served at
    ``skill://hotline/hotline/SKILL.md``. With a plugin, kubed-mcp's PLUG-72 refuses a
    resource of the server's own under ``agent://``.
    """

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        from kubed.mcp.plugins import to_mcp_form

        from .a2a.service import A2A
        from .caller import Caller, caller_of
        from .hub import Directory, Hub, Listening, Mail
        from .mcp import tools
        from .mcp.cancels import TaskCancels
        from .mcp.instructions import instructions, resource_tool_words_for
        from .mcp.library import A2ALibrary
        from .mcp.polls import TaskPolls
        from .mcp.visibility import HotlineVisibility

        async def caller() -> Caller:
            """The call's caller as it acts (``Directory.own``)."""
            return await (await mcp.resolve(Hub)).directory.own(caller_of())

        # One per call, so every tool and resource in a call sees one caller.
        mcp.transient(Caller, caller)
        tools.register(mcp)
        # Resolved on use, so registration builds nothing. The card's item is declared
        # with A2A off too, and misses there (MCP-19): only A2AComponent registers A2A.
        a2a_on = getattr(mcp.config, "a2a").enabled  # noqa: B009 - a section key
        mcp.add_library(
            A2ALibrary(
                lambda: mcp.resolve(Hub),
                (lambda: mcp.resolve(A2A)) if a2a_on else None,
                lambda: mcp.resolve(Mail),
                lambda: mcp.resolve(Listening),
            )
        )
        # The directory resolves on use, as ``Turns``'s Docket does: the container
        # builds nothing at registration.
        mcp.add_middleware(
            HotlineVisibility(
                lambda: mcp.resolve(Directory),
                lambda: mcp.resolve(Hub),
            )
        )
        # A parked task's tasks/cancel reaches the hub only through its park index.
        mcp.add_middleware(TaskCancels(lambda: mcp.resolve(Hub)))
        mcp.add_middleware(TaskPolls(lambda: mcp.resolve(Hub)))
        mcp.instructions(instructions)
        mcp.describe_resource_tools(
            list_resources=resource_tool_words_for("list_resources"),
            read_resource=resource_tool_words_for("read_resource"),
        )
        # Its links name a skill, as [listen](hotline:listen). Served, each is an
        # address.
        mcp.add_rewriter(to_mcp_form)
        mail = getattr(mcp.config, "mail")  # noqa: B009 - a section key
        mcp.add_rewriter(says_how_long(mail.answer_timeout))
        mcp.add_plugin(plugin_path())


class TasksComponent(Component):
    """kubed-mcp's tasks component, with Hotline's work, drain and carry (CFG-5).

    ``kubed.mcp.tasks`` imports FastMCP, and ``main.components()`` is built at import,
    so this registers kubed-mcp's own inside ``register``: ``hotline schema`` loads no
    FastMCP. It goes last in ``components()``, so ``HotlineVisibility``'s middleware
    runs before the carry (a bad ``Hotline-Agent`` is refused with its own text).
    """

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        from kubed.mcp import tasks

        from .caller import carried
        from .hub.work import WORK, stop_hub

        hub = getattr(mcp.config, "hub")  # noqa: B009 - a section key
        mail = getattr(mcp.config, "mail")  # noqa: B009 - a section key
        tasks.TasksComponent(
            concurrency=TASK_WORKERS,
            execution_ttl=execution_ttl(hub, mail, job_timeouts(mcp.config)),
            work=WORK,
            before_drain=(stop_hub,),
            carry=carried,
        ).register(mcp, section)


class A2AComponent(Component):
    """The A2A front door: Agent Cards and JSON-RPC, when ``a2a.enabled``. MCP reads a
    card through the ``a2a://`` library, which ``McpComponent`` adds."""

    section = A2ASettings

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        if not getattr(section, "enabled", True):
            return
        from .a2a import routes
        from .a2a.service import A2A

        mcp.singleton(A2A)
        routes.register(mcp)

    def health(self, section: BaseModel | None) -> dict[str, Any]:
        return {"enabled": bool(getattr(section, "enabled", True))}


class HttpComponent(Component):
    """The plain HTTP front door: the roster, the inbox's refusal, a backend's events,
    and the OpenAPI document's server."""

    def register(self, mcp: QuickMCP, section: BaseModel | None) -> None:
        from .http import routes

        routes.register(mcp)
        # Hotline serves at the root: OpenAPI's default server, said outright (HTTP-3).
        mcp.openapi_servers([{"url": "/"}])
