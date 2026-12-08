"""The entry point: Hotline's components, handed to kubed-mcp.

This file is the whole composition. ``components()`` is what the server is made of,
``build`` makes the server from a loaded config, and ``cli`` is the console script.
The command word, ``--help``, loading the config, the exit codes and ``run()`` are
kubed-mcp's, and so are the probes: its health built-in serves them.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from kubed.mcp import Cli, Command, Component, LoadedConfig, load_config

from .components import (
    A2AComponent,
    BackendsComponent,
    HttpComponent,
    HubComponent,
    McpComponent,
    MembersComponent,
    TasksComponent,
)
from .names import DISTRIBUTION, HEADER_PREFIX, SERVER_NAME, package_version

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def components() -> tuple[Component, ...]:
    """New instances each call: one load builds one server."""
    return (
        BackendsComponent(),
        HubComponent(),
        McpComponent(),
        A2AComponent(),
        HttpComponent(),
        MembersComponent(),
        # Last, so HotlineVisibility's middleware runs before the carry (a bad
        # Hotline-Agent is refused with its own text, not as an internal error).
        TasksComponent(),
    )


def build(loaded: LoadedConfig) -> QuickMCP:
    """The server over a loaded config. Everything else is the components'."""
    from kubed.mcp import QuickMCP

    return QuickMCP(
        SERVER_NAME,
        loaded=loaded,
        header_prefix=HEADER_PREFIX,
        version=package_version(),
        # The OpenAPI document's description and license come from its metadata.
        distribution=DISTRIBUTION,
    )


def create_app(config: Mapping[str, Any] | None = None) -> QuickMCP:
    """A server from ``config`` alone, for tests and generators: no file, env var
    or flag is read."""
    return build(load_config(components=components(), config=config or {}))


def _member_help(_invocation: object) -> int:
    from .member_cli import USAGE

    print(USAGE)
    return 0


def _hook_help(_invocation: object) -> int:
    from .hooks import USAGE

    print(USAGE)
    return 0


server = Cli(
    SERVER_NAME,
    build=build,
    components=components(),
    # For ``hotline --help`` alone: ``cli`` sends ``member`` and ``hook`` to their
    # modules before the Cli sees it.
    commands={
        "member": Command(
            _member_help, "compose", "join, heartbeat and leave as a member"
        ),
        "hook": Command(
            _hook_help, "compose", "deliver a member's mail through a harness's hooks"
        ),
    },
)


def cli(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    """The console script: ``hotline member ...`` goes to ``member_cli``, ``hotline
    hook ...`` to ``hooks``, anything else to kubed-mcp's ``Cli`` unchanged.

    TEMPORARY. A kubed-mcp command cannot take its own arguments or subcommands, so
    ``member`` and ``hook`` are dispatched here. This function exists only until
    kubed-io/quick-mcp#170 ("A Cli command can take its own arguments and
    subcommands") ships; then ``member`` and ``hook`` become real commands and this
    dispatcher is deleted, ``server`` becoming ``cli``.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    if args[:1] == ["member"]:
        from .member_cli import run

        return run(args[1:], env)
    if args[:1] == ["hook"]:
        from . import hooks

        return hooks.run(args[1:], env)
    return server(argv, environ)
