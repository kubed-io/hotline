"""Hotline's config sections, declared here and composed and loaded by kubed-mcp.

A keyed section belongs to the component that takes it (``Component.section``), which
is how it joins the config: nothing lists the sections in one place but ``main``.
The root section holds ``agents``, each entry typed by the installed backend its
``kind`` names (``backends.discover``). Loading, precedence (flag > env > file >
default), the schema and the boot line are ``kubed.mcp.load_config``'s.

This module imports no FastMCP, so ``hotline schema`` loads none.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Union

from kubed.mcp import Field as Item
from kubed.mcp import ServingSettings, config
from pydantic import BaseModel, Field

from .backends import STRICT, discover


@config("serving")
class HotlineServing(ServingSettings):
    """kubed-mcp's ``serving``, with a server's defaults in place of a library's.

    The image bakes no ``TRANSPORT``, ``HOST`` or ``PORT`` (PKG-10), so they live here.
    """

    transport: Literal["stdio", "http", "sse", "streamable-http"] = Item(
        "http",
        doc="The transport FastMCP serves on.",
        env="TRANSPORT",
        arg="--transport",
    )
    host: str = Item(
        "0.0.0.0",
        doc="The address an HTTP transport listens on.",
        env="HOST",
        arg="--host",
    )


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
    # TODO(kubed-io/hotline#3): CFG-6, max_wait below default_wait fails the load.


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
        doc="The agent /a2a and the root card serve; the sole agent when unset.",
        env="A2A_DEFAULT_AGENT",
        arg="--a2a-default-agent",
    )


def _agent_entry() -> Any:
    """What one entry of ``agents`` is: the ``config`` of whichever installed backend
    its ``kind`` names, so each kind's own fields are validated and in the schema."""
    models = tuple(backend.config for backend in discover().values())
    if len(models) == 1:
        return models[0]
    return Annotated[Union[models], Field(discriminator="kind")]  # noqa: UP007


AgentEntry = _agent_entry()


@config()
class HotlineConfig(BaseModel):
    """The root section: the agents this hub fronts."""

    model_config = STRICT

    agents: list[AgentEntry] = Item(
        default_factory=list,
        doc="The configured agents, as a YAML list or a JSON array. An entry's kind "
        "names an installed backend, which adds its own fields.",
        env="HOTLINE_AGENTS",
        arg="--agents",
    )
    # TODO(kubed-io/hotline#3): CFG-9, two agents with one name fail the load.
    # TODO(kubed-io/hotline#3): CFG-7, an a2a.default_agent that names no agent
    # fails the load. It reads another section, so it is a validator on this root
    # section, which kubed-mcp runs on the composed config.


# The sections no component takes: a built-in's subclass replaces it by its key.
SECTIONS: tuple[type[BaseModel], ...] = (HotlineServing,)
