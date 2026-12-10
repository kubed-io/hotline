"""The entry point: Hotline's components, handed to kubed-mcp.

This file is the whole composition. ``components()`` is what the server is made of,
``build`` makes the server from a loaded config, and ``cli`` is the console script.
The command word, ``--help``, loading the config, the exit codes and ``run()`` are
kubed-mcp's, and so are the probes: its health built-in serves them. ``member`` and
``hook`` are kubed-mcp commands with arguments of their own.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    import argparse

    from kubed.mcp import QuickMCP
    from kubed.mcp.cli import Invocation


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


def _member_arguments(parser: argparse.ArgumentParser) -> None:
    from .member_cli import arguments

    arguments(parser)


def _member(invocation: Invocation) -> int:
    from .member_cli import execute

    assert invocation.args is not None
    return execute(invocation.args, invocation.environ)


def _hook_arguments(parser: argparse.ArgumentParser) -> None:
    from .hooks import arguments

    arguments(parser)


def _hook(invocation: Invocation) -> int:
    from .hooks import handle

    assert invocation.args is not None
    return handle(invocation.args.event, invocation.environ)


# The console script. ``member`` and ``hook`` parse their own arguments, and import
# their modules only when they run (or ``--help`` lists them): neither loads FastMCP.
cli = Cli(
    SERVER_NAME,
    build=build,
    components=components(),
    commands={
        "member": Command(
            _member,
            "compose",
            "join, heartbeat and leave as a member",
            arguments=_member_arguments,
        ),
        "hook": Command(
            _hook,
            "compose",
            "deliver a member's mail through a harness's hooks",
            arguments=_hook_arguments,
        ),
    },
)
