"""The entry point: Hotline's components, handed to kubed-mcp.

This file is the whole composition. ``components()`` is what the server is made of,
``build`` makes the server from a loaded config, and ``cli`` is the console script.
The command word, ``--help``, loading the config, the exit codes and ``run()`` are
kubed-mcp's, and so are the probes: its health built-in serves them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from kubed.mcp import Cli, Component, LoadedConfig, load_config
from kubed.mcp.auth import OidcAuth, TokenAuth

from .components import (
    A2AComponent,
    BackendsComponent,
    HttpComponent,
    HubComponent,
    MailComponent,
    McpComponent,
    TasksComponent,
)
from .names import DISTRIBUTION, HEADER_PREFIX, SERVER_NAME, package_version

if TYPE_CHECKING:
    from kubed.mcp import QuickMCP


def components() -> tuple[Component, ...]:
    """New instances each call: one load builds one server."""
    return (
        BackendsComponent(),
        MailComponent(),
        HubComponent(),
        McpComponent(),
        A2AComponent(),
        HttpComponent(),
        # Sign-in (CFG-17, AUTH-1).
        TokenAuth(),
        OidcAuth(),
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


# The console script: kubed-mcp's own commands (CLI-2), and none of Hotline's.
cli = Cli(SERVER_NAME, build=build, components=components())
