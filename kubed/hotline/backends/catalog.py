"""The AI Catalogs Hotline reads (CFG-24): one entry of the config's ``catalogs``.

A catalog is a source of live agents (BCK-39), in a namespace of its own, its name
(MAIL-42). Its checks against the rest of the config are the root section's.
"""

from __future__ import annotations

from ipaddress import ip_network
from typing import Annotated
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, field_validator

from ..domain import InvalidSelection, Selection, catalog_agents_of
from ..domain.tenant import SLUG
from .base import PLACEHOLDER, STRICT, AgentAuth
from .live import LiveSource
from .outbound import origin_of


def _https_url(value: str) -> str:
    """An ``https`` URL with a host, no userinfo and no ``{placeholder}`` (CFG-24).
    The message never quotes the value."""
    if PLACEHOLDER.search(value):
        raise ValueError("must not hold a placeholder")
    try:  # urllib's own messages quote the netloc, userinfo included
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        raise ValueError("must be an https URL") from None
    if "@" in parts.netloc:
        raise ValueError("must not embed a credential: put it in auth")
    if parts.scheme != "https" or not host:
        raise ValueError("must be an https URL")
    return value


CatalogUrl = Annotated[str, AfterValidator(_https_url)]
"""A catalog's ``url``: an absolute ``https`` URL with a host (CFG-24)."""


def _network(value: str) -> str:
    """A CIDR network, as ``ip_network`` reads it with host bits allowed, kept as
    written. The message never quotes the value."""
    try:
        ip_network(value, strict=False)
    except ValueError:
        raise ValueError("must be an IP network, such as 10.0.0.0/8") from None
    return value


class CatalogEntry(BaseModel):
    """One entry of the config's ``catalogs`` (CFG-24)."""

    model_config = STRICT

    name: str = Field(
        pattern=SLUG,
        description="The catalog's name, and the namespace its agents are in "
        "(MAIL-42).",
    )
    url: CatalogUrl = Field(
        description="The catalog: an https URL with a host, no userinfo and no "
        "placeholder. Another Hotline's is its base URL and "
        "/.well-known/ai-catalog.json."
    )
    auth: AgentAuth = Field(
        default_factory=AgentAuth,
        description="Sent with the catalog's read, only to url's origin (BCK-36).",
    )
    backend: str = Field(
        pattern=SLUG,
        description="The a2a backends entry that carries its agents; its card_url is "
        '"{card}".',
    )
    agents: str | None = Field(
        None,
        description="Which of its agents to take, matched against each one's address "
        "in the catalog's namespace: a selection in Hotline-Agents' grammar, with no "
        "alias, no label: item and no full address. Every agent when unset.",
    )
    tenants: list[Annotated[str, Field(pattern=SLUG)]] | None = Field(
        None,
        min_length=1,
        description="The tenants its agents are in (TNT-5); in every tenant when "
        "unset.",
    )
    networks: list[Annotated[str, AfterValidator(_network)]] = Field(
        default_factory=list,
        description="The networks, as CIDRs, a card or an interface on another origin "
        "may be in, past the public-address check (BCK-37).",
    )
    sender: bool = Field(False, description="Tell its agents who sends (BCK-38).")
    every: int = Field(
        300, ge=30, description="Seconds between two reads of the catalog (BCK-40)."
    )

    @field_validator("agents")
    @classmethod
    def _agents_is_a_selection(cls, agents: str | None) -> str | None:
        """Names its item by position only, never its text (CFG-24)."""
        try:
            catalog_agents_of(agents)
        except InvalidSelection as refused:
            raise ValueError(str(refused)) from None
        return agents

    @property
    def selection(self) -> Selection:
        """``agents``, parsed."""
        return catalog_agents_of(self.agents)


def source_of(entry: CatalogEntry) -> LiveSource:
    """The catalog as a source (BCK-39): its name as both the source's name and its
    namespace, its tenants, its ``url``'s one origin, its networks (BCK-37) and its
    sender switch (BCK-38)."""
    return LiveSource(
        name=entry.name,
        namespace=entry.name,
        tenants=None if entry.tenants is None else tuple(entry.tenants),
        origins=(origin_of(entry.url),),
        networks=tuple(entry.networks),
        sender=entry.sender,
    )
