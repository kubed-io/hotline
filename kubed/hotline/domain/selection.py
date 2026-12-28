"""Which agents a session is scoped to: the ``Hotline-Agents`` header (MCP-23).

A selection is items split on ``,`` (OR); an item is conditions split on ``;`` (AND):
a name or glob (``name``, ``namespace/name``, ``*/cluster-*``), or a full address
(``docs@dana.claude``, ``web/docs@claude``; MAIL-25), which a glob never is.
This module owns the grammar, the matching and the refusal texts; the directory only
asks ``matches``. An address is split only by ``config.address``.
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from functools import lru_cache

from pydantic import BaseModel, ConfigDict

from .cards import AgentCard
from .errors import InvalidSelection

STRICT = ConfigDict(extra="forbid", frozen=True)

# ``backends.base.SLUG`` without its anchors; a test holds the two equal.
SLUG_PART = r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?"

SHAPE = "must be [alias=]name, [alias=]namespace/name or a glob, joined with ';'."
ALIASED = "can't give an alias to a glob or a ';' condition."
NO_ALIAS = "can't give an alias."
# A notifier's ``addresses`` item that is a full address (CFG-19).
FULL = "is a full address; a notifier covers names."

# An accept list (TNT-12) is this grammar under another name, without aliases.
ACCEPTS = "accepts"
MAX_ACCEPTS = 4096

# A notifier entry's names (MAIL-41): this grammar too, without aliases. A ``label:``
# item is a bad item everywhere; only here it keeps #149's own text (CFG-19).
ADDRESSES = "addresses"
NO_LABEL = "can't name a label."

# A catalog's ``agents`` (CFG-24): this grammar too, without aliases, labels or full
# addresses, matched against ``<catalog>/<agent>``.
CATALOG_AGENTS = "catalogs agents"
NAMES_ONLY = "is a full address; a catalog's agents are names."

_ALIAS = re.compile(rf"^(?P<alias>{SLUG_PART})=(?P<rest>.*)$", re.DOTALL)
_SLUG = re.compile(SLUG_PART)
# A glob part: 1 to 64 of a slug's characters and ``*``, with at least one ``*``.
_GLOB = re.compile(r"(?=.*\*)[a-z0-9*-]{1,64}")
# What follows a full address's ``@``: ``<user>.<client>`` or ``<client>`` (MAIL-24).
_AT = re.compile(rf"{SLUG_PART}(\.{SLUG_PART})?")

# An item that is safe to quote: no control character, no huge value.
_QUOTABLE = re.compile(r"^[A-Za-z0-9_./*=:;%@-]{1,200}$")


class NameCondition(BaseModel):
    """``namespace/name``, either part a slug or a glob (``*`` is any run of slug
    characters, empty included); or, with ``at``, the full address
    ``namespace/name@at`` of one inbox (MAIL-25)."""

    model_config = STRICT

    namespace: str
    name: str
    at: str | None = None

    @property
    def exact(self) -> bool:
        return "*" not in self.namespace and "*" not in self.name

    @property
    def address(self) -> str:
        """The canonical address it names, its ``@`` part included."""
        where = f"{self.namespace}/{self.name}"
        return where if self.at is None else f"{where}@{self.at}"

    def matches(self, namespace: str, name: str, full: str | None = None) -> bool:
        """A name or glob by ``namespace/name``; a full address only by ``full``, the
        agent's own canonical full address, so never a name alone (MAIL-25)."""
        if self.at is not None:
            return full == self.address
        # fnmatch's ``*`` runs without backtracking, so no glob can stall the hub; a
        # glob holds only ``[a-z0-9*-]``, and a name is a slug, so it is the same match.
        return fnmatchcase(namespace, self.namespace) and fnmatchcase(name, self.name)


class LabelItem(ValueError):
    """A ``label:`` condition: no longer in the grammar (MCP-23)."""


def is_name_part(text: str) -> bool:
    """A name part as shown (MAIL-24): a slug, or a full address's ``<name>@<user>.
    <client>`` or ``<name>@<client>``, slugs throughout."""
    name, sign, at = text.partition("@")
    return bool(_SLUG.fullmatch(name)) and (not sign or bool(_AT.fullmatch(at)))


def _name(text: str) -> NameCondition:
    text, sign, at = text.partition("@")
    namespace, slash, name = text.rpartition("/")
    if slash and "/" in namespace:
        raise ValueError("more than one slash")
    parts = (namespace if slash else "default", name)
    if not all(_SLUG.fullmatch(p) or _GLOB.fullmatch(p) for p in parts):
        raise ValueError("not a name or glob")
    if not sign:
        return NameCondition(namespace=parts[0], name=parts[1])
    # A full address: slugs throughout, never a glob (MAIL-25).
    if not (all(_SLUG.fullmatch(p) for p in parts) and _AT.fullmatch(at)):
        raise ValueError("not a full address")
    return NameCondition(namespace=parts[0], name=parts[1], at=at)


def _condition(text: str) -> NameCondition:
    if text.startswith("label:"):
        raise LabelItem("a label")
    return _name(text)


class SelectionItem(BaseModel):
    model_config = STRICT

    position: int
    text: str
    alias: str | None
    conditions: tuple[NameCondition, ...]

    @property
    def exact(self) -> str | None:
        """The canonical address of an item that is one name with no ``*``, or one
        full address."""
        if len(self.conditions) == 1:
            only = self.conditions[0]
            if only.exact:
                return only.address
        return None

    @property
    def name(self) -> str | None:
        """The canonical ``namespace/name`` an exact item names, its ``@`` part
        dropped."""
        if self.exact is None:
            return None
        only = self.conditions[0]
        return f"{only.namespace}/{only.name}"

    def matches(self, namespace: str, name: str, full: str | None = None) -> bool:
        """Every condition holds for the agent at ``namespace/name``, whose own
        canonical full address, for an inbox, is ``full`` (MAIL-25)."""
        return all(c.matches(namespace, name, full) for c in self.conditions)

    def named(self, *, quoted: bool = True) -> str:
        """The item as a refusal names it: quoted only when that is safe and wanted."""
        if quoted and _QUOTABLE.match(self.text):
            return f"item {self.position} '{self.text}'"
        return f"item {self.position}"


def _item(position: int, text: str, source: str, quoted: bool) -> SelectionItem:
    alias = None
    rest = text
    match = _ALIAS.match(text)
    if match is not None:
        alias, rest = match["alias"], match["rest"]
    shown = SelectionItem(position=position, text=text, alias=None, conditions=())
    try:
        conditions = tuple(_condition(part.strip()) for part in rest.split(";"))
    except LabelItem:
        named = shown.named(quoted=quoted)
        why = NO_LABEL if source == ADDRESSES else SHAPE
        raise InvalidSelection(f"{source} {named} {why}") from None
    except ValueError:
        named = shown.named(quoted=quoted)
        raise InvalidSelection(f"{source} {named} {SHAPE}") from None
    item = SelectionItem(
        position=position, text=text, alias=alias, conditions=conditions
    )
    if alias is not None and item.exact is None:
        raise InvalidSelection(f"{source} {item.named(quoted=quoted)} {ALIASED}")
    return item


class Selection(BaseModel):
    """The agents a session sees; ``items`` is None for every agent."""

    model_config = STRICT

    items: tuple[SelectionItem, ...] | None

    @classmethod
    def parse(
        cls,
        value: str | None,
        *,
        source: str = "Hotline-Agents",
        quoted: bool = True,
    ) -> Selection:
        """``source`` begins every refusal; ``quoted`` False names an item by position
        only (a refusal that must not echo the text)."""
        if value is None:
            return EVERY
        items: list[SelectionItem] = []
        for part in value.split(","):
            text = part.strip()
            if text:
                items.append(_item(len(items) + 1, text, source, quoted))
        if not items:
            raise InvalidSelection(f"{source} names no agent.")
        return cls(items=tuple(items))

    def matches(self, namespace: str, name: str, full: str | None = None) -> bool:
        """Any item matches; every agent when there are no items. ``full`` is as
        ``SelectionItem.matches`` takes it."""
        if self.items is None:
            return True
        return any(item.matches(namespace, name, full) for item in self.items)


EVERY = Selection(items=None)


def _unaliased(text: str, source: str) -> Selection:
    """``text`` in this grammar without aliases, named by position only."""
    if len(text) > MAX_ACCEPTS:
        raise InvalidSelection(f"{source} is at most {MAX_ACCEPTS} characters.")
    parsed = Selection.parse(text, source=source, quoted=False)
    for item in parsed.items or ():
        if item.alias is not None:
            raise InvalidSelection(f"{source} {item.named(quoted=False)} {NO_ALIAS}")
    return parsed


@lru_cache(maxsize=1024)
def _accepts(text: str) -> Selection:
    return _unaliased(text, ACCEPTS)


def accepts_of(text: str | None) -> Selection:
    """Who may send to an agent (TNT-12): ``text`` in this grammar, matched against
    the caller's address and its full address (MAIL-25); None is every caller.
    Cached: a card's text is parsed on every check. A refusal names an item by
    position only, never its text."""
    if text is None:
        return EVERY
    return _accepts(text)


@lru_cache(maxsize=256)
def addresses_of(text: str) -> Selection:
    """The names a notifier entry covers (MAIL-41): ``text`` in this grammar, with no
    alias, matched against a name alone; a
    ``label:`` item is ``NO_LABEL`` (CFG-19). Cached, as ``accepts_of`` is. A refusal
    names an item by position only, never its text. A full address names one inbox,
    never a name, so an item with one, a ``;`` condition's included, is refused too
    (CFG-19)."""
    return _names_only(text, ADDRESSES, FULL)


def _names_only(text: str, source: str, why: str) -> Selection:
    """``text`` without aliases, and with no full address in any condition: ``why``
    says so, naming the item by position."""
    parsed = _unaliased(text, source)
    for item in parsed.items or ():
        if any(c.at is not None for c in item.conditions):
            raise InvalidSelection(f"{source} {item.named(quoted=False)} {why}")
    return parsed


@lru_cache(maxsize=256)
def _catalog_agents(text: str) -> Selection:
    return _names_only(text, CATALOG_AGENTS, NAMES_ONLY)


def catalog_agents_of(text: str | None) -> Selection:
    """Which of a catalog's agents Hotline takes (CFG-24): ``text`` as
    ``addresses_of`` reads it, matched against ``<catalog>/<agent>``; None is every
    agent. Cached. A refusal names an item by position only, never its text."""
    if text is None:
        return EVERY
    return _catalog_agents(text)


class AgentTool(BaseModel):
    """An agent as a tool: the tool's name, the card it stands for, and the
    canonical address its calls send to, an inbox's full one (MCP-26, MAIL-25)."""

    model_config = STRICT

    tool: str
    card: AgentCard
    to: str
