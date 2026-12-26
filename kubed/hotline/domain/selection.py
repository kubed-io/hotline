"""Which agents a session is scoped to: the ``Hotline-Agents`` header (MCP-23).

A selection is items split on ``,`` (OR); an item is conditions split on ``;`` (AND):
a name or glob (``name``, ``namespace/name``, ``*/cluster-*``) or ``label:KEY[=VALUE]``.
This module owns the grammar, the matching and the refusal texts; the directory only
asks ``matches``. An address is split only by ``config.address``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from fnmatch import fnmatchcase
from functools import lru_cache
from urllib.parse import unquote_to_bytes

from pydantic import BaseModel, ConfigDict

from .cards import AgentCard
from .errors import InvalidSelection
from .members import LABEL_KEY, MAX_LABEL_VALUE, MEMBER_TOOLS, TOOL_NAME, has_control

STRICT = ConfigDict(extra="forbid", frozen=True)

# ``backends.base.SLUG`` without its anchors; a test holds the two equal.
SLUG_PART = r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?"

SHAPE = (
    "must be [alias=]name, [alias=]namespace/name, a glob or label:KEY[=VALUE], "
    "joined with ';'."
)
ALIASED = "can't give an alias to a glob, a label or a ';' condition."
NO_ALIAS = "can't give an alias."

# An accept list (TNT-12) is this grammar under another name, without aliases.
ACCEPTS = "accepts"
MAX_ACCEPTS = 4096

# A notifier entry's names (MAIL-41): this grammar too, without aliases or labels.
ADDRESSES = "addresses"
NO_LABEL = "can't name a label."

_ALIAS = re.compile(rf"^(?P<alias>{SLUG_PART})=(?P<rest>.*)$", re.DOTALL)
_SLUG = re.compile(SLUG_PART)
# A glob part: 1 to 64 of a slug's characters and ``*``, with at least one ``*``.
_GLOB = re.compile(r"(?=.*\*)[a-z0-9*-]{1,64}")

# An item that is safe to quote: no control character, no huge value.
_QUOTABLE = re.compile(r"^[A-Za-z0-9_./*=:;%-]{1,200}$")


class NameCondition(BaseModel):
    """``namespace/name``, either part a slug or a glob (``*`` is any run of slug
    characters, empty included)."""

    model_config = STRICT

    namespace: str
    name: str

    @property
    def exact(self) -> bool:
        return "*" not in self.namespace and "*" not in self.name

    def matches(self, namespace: str, name: str) -> bool:
        # fnmatch's ``*`` runs without backtracking, so no glob can stall the hub; a
        # glob holds only ``[a-z0-9*-]``, and a name is a slug, so it is the same match.
        return fnmatchcase(namespace, self.namespace) and fnmatchcase(name, self.name)


class LabelCondition(BaseModel):
    """``label:KEY`` (the key is present) or ``label:KEY=VALUE`` (and has that value);
    both decoded."""

    model_config = STRICT

    key: str
    value: str | None

    def matches(self, labels: Mapping[str, str]) -> bool:
        if self.key not in labels:
            return False
        return self.value is None or labels[self.key] == self.value


Condition = NameCondition | LabelCondition


def _decoded(text: str) -> str:
    """``text`` percent-decoded as UTF-8; a ``%`` without two hex digits, or bytes
    that aren't UTF-8, raise ValueError."""
    for i, char in enumerate(text):
        if char == "%" and not re.fullmatch(r"[0-9A-Fa-f]{2}", text[i + 1 : i + 3]):
            raise ValueError("a bad escape")
    return unquote_to_bytes(text).decode("utf-8")


def _name(text: str) -> NameCondition:
    namespace, slash, name = text.rpartition("/")
    if slash and "/" in namespace:
        raise ValueError("more than one slash")
    parts = (namespace if slash else "default", name)
    if not all(_SLUG.fullmatch(p) or _GLOB.fullmatch(p) for p in parts):
        raise ValueError("not a name or glob")
    return NameCondition(namespace=parts[0], name=parts[1])


def _label(text: str) -> LabelCondition:
    if any(c.isspace() or has_control(c) for c in text):
        raise ValueError("a label is written without whitespace; %20 is a space")
    key, equals, value = text.partition("=")
    key = _decoded(key)
    if not LABEL_KEY.fullmatch(key):
        raise ValueError("a bad label key")
    if not equals:
        return LabelCondition(key=key, value=None)
    value = _decoded(value)
    if len(value) > MAX_LABEL_VALUE or has_control(value):
        raise ValueError("a bad label value")
    return LabelCondition(key=key, value=value)


def _condition(text: str) -> Condition:
    if text.startswith("label:"):
        return _label(text[len("label:") :])
    return _name(text)


class SelectionItem(BaseModel):
    model_config = STRICT

    position: int
    text: str
    alias: str | None
    conditions: tuple[Condition, ...]

    @property
    def exact(self) -> str | None:
        """The canonical address of an item that is one name with no ``*``."""
        if len(self.conditions) == 1:
            only = self.conditions[0]
            if isinstance(only, NameCondition) and only.exact:
                return f"{only.namespace}/{only.name}"
        return None

    def matches(self, namespace: str, name: str, labels: Mapping[str, str]) -> bool:
        """Every condition holds for the agent at ``namespace/name`` with ``labels``."""
        return all(
            c.matches(namespace, name)
            if isinstance(c, NameCondition)
            else c.matches(labels)
            for c in self.conditions
        )

    def named(self, *, quoted: bool = True) -> str:
        """The item as a refusal names it: quoted only when that is safe and wanted."""
        if quoted and _QUOTABLE.match(self.text):
            return f"item {self.position} '{self.text}'"
        return f"item {self.position}"


def _item(
    position: int, text: str, source: str, quoted: bool, tools: bool
) -> SelectionItem:
    alias = None
    rest = text
    match = _ALIAS.match(text)
    if match is not None:
        alias, rest = match["alias"], match["rest"]
    shown = SelectionItem(position=position, text=text, alias=None, conditions=())
    try:
        conditions = tuple(_condition(part.strip()) for part in rest.split(";"))
    except ValueError:
        named = shown.named(quoted=quoted)
        raise InvalidSelection(f"{source} {named} {SHAPE}") from None
    item = SelectionItem(
        position=position, text=text, alias=alias, conditions=conditions
    )
    if alias is not None and item.exact is None:
        raise InvalidSelection(f"{source} {item.named(quoted=quoted)} {ALIASED}")
    # The tool an item lists is its alias, else its name (MCP-25): never a membership
    # tool's, which the ``agents`` mode lists beside it (MCP-4, MAIL-15).
    if tools and (alias or (item.exact or "").rpartition("/")[2]) in MEMBER_TOOLS:
        raise InvalidSelection(f"{source} {item.named(quoted=quoted)} {TOOL_NAME}.")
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
        tools: bool = True,
    ) -> Selection:
        """``source`` begins every refusal; ``quoted`` False names an item by position
        only (a refusal that must not echo the text); ``tools`` False is a selection
        no tool is listed from, which may name ``join`` or ``leave``."""
        if value is None:
            return EVERY
        items: list[SelectionItem] = []
        for part in value.split(","):
            text = part.strip()
            if text:
                items.append(_item(len(items) + 1, text, source, quoted, tools))
        if not items:
            raise InvalidSelection(f"{source} names no agent.")
        return cls(items=tuple(items))

    def matches(self, namespace: str, name: str, labels: Mapping[str, str]) -> bool:
        """Any item matches; every agent when there are no items."""
        if self.items is None:
            return True
        return any(item.matches(namespace, name, labels) for item in self.items)


EVERY = Selection(items=None)


def _unaliased(text: str, source: str) -> Selection:
    """``text`` in this grammar without aliases, named by position only."""
    if len(text) > MAX_ACCEPTS:
        raise InvalidSelection(f"{source} is at most {MAX_ACCEPTS} characters.")
    parsed = Selection.parse(text, source=source, quoted=False, tools=False)
    for item in parsed.items or ():
        if item.alias is not None:
            raise InvalidSelection(f"{source} {item.named(quoted=False)} {NO_ALIAS}")
    return parsed


@lru_cache(maxsize=1024)
def _accepts(text: str) -> Selection:
    return _unaliased(text, ACCEPTS)


def accepts_of(text: str | None) -> Selection:
    """Who may send to an agent (TNT-12): ``text`` in this grammar, matched against
    the caller's address and labels; None is every caller. Cached: a card's text is
    parsed on every check. A refusal names an item by position only, never its text."""
    if text is None:
        return EVERY
    return _accepts(text)


@lru_cache(maxsize=256)
def addresses_of(text: str) -> Selection:
    """The names a notifier entry covers (MAIL-41): ``text`` in this grammar, with no
    alias and no ``label:`` item, matched against a name alone. Cached, as
    ``accepts_of`` is. A refusal names an item by position only, never its text."""
    parsed = _unaliased(text, ADDRESSES)
    for item in parsed.items or ():
        if any(isinstance(c, LabelCondition) for c in item.conditions):
            raise InvalidSelection(f"{ADDRESSES} {item.named(quoted=False)} {NO_LABEL}")
    return parsed


class AgentTool(BaseModel):
    """An agent as a tool: the tool's name and the card it stands for."""

    model_config = STRICT

    tool: str
    card: AgentCard
