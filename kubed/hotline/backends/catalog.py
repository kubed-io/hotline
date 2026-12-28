"""The AI Catalogs Hotline reads (CFG-24): one entry of the config's ``catalogs``.

A catalog is a source of live agents (BCK-39), in a namespace of its own, its name
(MAIL-42). Its checks against the rest of the config are the root section's.
``parse_catalog`` reads its document into live agents (BCK-40), pure.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from ipaddress import ip_network
from typing import Annotated, Any
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, Field, field_validator

from ..domain import InvalidSelection, Selection, catalog_agents_of
from ..domain.tenant import SLUG
from .base import PLACEHOLDER, STRICT, AgentAuth
from .live import LiveAgent, LiveSource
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
    namespace, its tenants, its ``url``'s one origin, its networks (BCK-37), its
    sender switch (BCK-38) and which of its agents it takes (CFG-24)."""
    return LiveSource(
        name=entry.name,
        namespace=entry.name,
        tenants=None if entry.tenants is None else tuple(entry.tenants),
        origins=(origin_of(entry.url),),
        networks=tuple(entry.networks),
        sender=entry.sender,
        selection=entry.selection,
    )


CATALOG_MAX = 1_048_576
"""The most of a catalog's body read, in bytes (BCK-40)."""
ENTRIES_MAX = 500
"""The entries read of one catalog (BCK-40): ``records.LIVE_MAX``, a test holds."""
A2A_CARD = "application/a2a-agent-card+json"
"""The one entry ``type`` taken (BCK-40)."""
NAME_MAX = 63

_VERSION = re.compile(r"[0-9]+\.[0-9]+")
_NOT_SLUG = re.compile(r"[^a-z0-9]+")
_URN = "urn:air:"


class CatalogUnread(Exception):
    """A catalog read that failed (BCK-40). ``kind`` is the fixed word its WARNING
    gives: ``NotJson``, ``NotACatalog``, ``TooLarge``, ``HTTP <status>``, or a
    transport error's type. It never quotes the URL, the body or a value."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class CatalogRead:
    """What a catalog's document comes to: its agents, in its order, and how many
    entries were skipped, by reason (``type``, ``url``, ``name``, ``unselected``,
    ``taken`` and ``over``), a reason with none left out."""

    agents: tuple[LiveAgent, ...]
    skipped: Mapping[str, int]


def _slug(text: Any) -> str:
    """BCK-40's slug: lowercased, each run outside ``a-z0-9`` one ``-``, trimmed of
    ``-`` and cut to ``NAME_MAX``, trimmed again; ``""`` for anything but text."""
    if not isinstance(text, str):
        return ""
    return _NOT_SLUG.sub("-", text.lower()).strip("-")[:NAME_MAX].rstrip("-")


def name_of(entry: Mapping[str, Any]) -> str:
    """An entry's name (BCK-40): the last ``/`` segment of a ``urn:air:``
    identifier's fourth ``:`` part, slugged, else its ``displayName`` slugged, else
    ``""``."""
    identifier = entry.get("identifier")
    if isinstance(identifier, str) and identifier.startswith(_URN):
        parts = identifier.split(":")
        if len(parts) > 3:
            name = _slug(parts[3].rpartition("/")[2])
            if name:
                return name
    return _slug(entry.get("displayName"))


def _is_card_url(url: Any) -> bool:
    """An absolute ``https`` URL with a host and no userinfo (BCK-40), with nothing
    in it a live agent's ``params`` would clean out (BCK-39)."""
    if not isinstance(url, str) or any(c.isspace() or not c.isprintable() for c in url):
        return False
    try:  # an out-of-range port, or a bad IPv6 literal
        parts = urlsplit(url)
        parts.port  # noqa: B018 - read for its ValueError
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc


def _entries(body: bytes) -> list[Any]:
    """The document's ``entries``.

    Raises:
        CatalogUnread: ``NotJson``, or ``NotACatalog`` for anything but an object
            with a ``<major>.<minor>`` ``specVersion`` and an ``entries`` array.
    """
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):  # bad JSON or text, or too deep
        raise CatalogUnread("NotJson") from None
    if not isinstance(document, dict):
        raise CatalogUnread("NotACatalog")
    version, entries = document.get("specVersion"), document.get("entries")
    if not (isinstance(version, str) and _VERSION.fullmatch(version)):
        raise CatalogUnread("NotACatalog")
    if not isinstance(entries, list):
        raise CatalogUnread("NotACatalog")
    return entries


def _skip_reason(entry: Any, name: str, catalog: CatalogEntry) -> str | None:
    if not isinstance(entry, Mapping) or entry.get("type") != A2A_CARD:
        return "type"
    if not _is_card_url(entry.get("url")):
        return "url"
    if not name:
        return "name"
    if not catalog.selection.matches(catalog.name, name):
        return "unselected"
    return None


def parse_catalog(body: bytes, catalog: CatalogEntry) -> CatalogRead:
    """``catalog``'s document as live agents (BCK-40): the first ``ENTRIES_MAX``
    entries, each A2A card at an ``https`` URL whose name ``agents`` selects and no
    entry before it took. An agent's title and description are the entry's when
    text, cleaned and cut by ``LiveAgent``, and its ``params`` are ``{card: url}``.

    Raises:
        CatalogUnread: the document is no catalog (``NotJson``, ``NotACatalog``).
    """
    entries = _entries(body)
    skipped: Counter[str] = Counter()
    if len(entries) > ENTRIES_MAX:
        skipped["over"] = len(entries) - ENTRIES_MAX
    agents: dict[str, LiveAgent] = {}
    for entry in entries[:ENTRIES_MAX]:
        name = name_of(entry) if isinstance(entry, Mapping) else ""
        reason = _skip_reason(entry, name, catalog)
        if reason is None and name in agents:
            reason = "taken"
        if reason is not None:
            skipped[reason] += 1
            continue
        text = {
            key: entry[member]
            for key, member in (
                ("title", "displayName"),
                ("description", "description"),
            )
            if isinstance(entry.get(member), str)
        }
        agents[name] = LiveAgent(
            name=name,
            backend=catalog.backend,
            params={"card": entry["url"]},
            **text,
        )
    return CatalogRead(agents=tuple(agents.values()), skipped=dict(skipped))
