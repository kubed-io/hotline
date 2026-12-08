"""Which agents a session is scoped to: the ``Hotline-Agents`` header (MCP-23).

A selection is items split on ``,`` (OR); an item is conditions split on ``;`` (AND):
a name or glob (``name``, ``namespace/name``, ``*/cluster-*``) or ``label:KEY[=VALUE]``.
This module owns the grammar, the matching and the refusal texts; the directory only
asks ``matches``. An address is split only by ``config.address``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from functools import lru_cache
from urllib.parse import unquote_to_bytes

from pydantic import BaseModel, ConfigDict

from .cards import AgentCard
from .errors import InvalidSelection
from .members import LABEL_KEY, MAX_LABEL_VALUE, _has_control

STRICT = ConfigDict(extra="forbid", frozen=True)

# ``backends.base.SLUG`` without its anchors; a test holds the two equal.
SLUG_PART = r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?"

SHAPE = (
    "must be [alias=]name, [alias=]namespace/name, a glob or label:KEY[=VALUE], "
    "joined with ';'."
)
ALIASED = "can't give an alias to a glob, a label or a ';' condition."

_ALIAS = re.compile(rf"^(?P<alias>{SLUG_PART})=(?P<rest>.*)$", re.DOTALL)
_SLUG = re.compile(rf"^{SLUG_PART}$")
# A glob part: 1 to 64 of a slug's characters and ``*``, with at least one ``*``.
_GLOB = re.compile(r"^(?=.*\*)[a-z0-9*-]{1,64}$")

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
        return _part(self.namespace).fullmatch(namespace) is not None and (
            _part(self.name).fullmatch(name) is not None
        )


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


@lru_cache(maxsize=256)
def _part(glob: str) -> re.Pattern[str]:
    return re.compile("[a-z0-9-]*".join(re.escape(p) for p in glob.split("*")))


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
    if not all(_SLUG.match(p) or _GLOB.match(p) for p in parts):
        raise ValueError("not a name or glob")
    return NameCondition(namespace=parts[0], name=parts[1])


def _label(text: str) -> LabelCondition:
    if any(c.isspace() or _has_control(c) for c in text):
        raise ValueError("a label is written without whitespace; %20 is a space")
    key, equals, value = text.partition("=")
    key = _decoded(key)
    if not LABEL_KEY.fullmatch(key):
        raise ValueError("a bad label key")
    if not equals:
        return LabelCondition(key=key, value=None)
    value = _decoded(value)
    if len(value) > MAX_LABEL_VALUE or _has_control(value):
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

    def named(self) -> str:
        """The item as a refusal names it: quoted only when that is safe."""
        if _QUOTABLE.match(self.text):
            return f"item {self.position} '{self.text}'"
        return f"item {self.position}"


def _item(position: int, text: str) -> SelectionItem:
    alias = None
    rest = text
    match = _ALIAS.match(text)
    if match is not None:
        alias, rest = match["alias"], match["rest"]
    shown = SelectionItem(position=position, text=text, alias=None, conditions=())
    try:
        conditions = tuple(_condition(part.strip()) for part in rest.split(";"))
    except ValueError:
        raise InvalidSelection(f"Hotline-Agents {shown.named()} {SHAPE}") from None
    item = SelectionItem(
        position=position, text=text, alias=alias, conditions=conditions
    )
    if alias is not None and item.exact is None:
        raise InvalidSelection(f"Hotline-Agents {item.named()} {ALIASED}")
    return item


class Selection(BaseModel):
    """The agents a session sees; ``items`` is None for every agent."""

    model_config = STRICT

    items: tuple[SelectionItem, ...] | None

    @classmethod
    def parse(cls, value: str | None) -> Selection:
        if value is None:
            return EVERY
        items: list[SelectionItem] = []
        for part in value.split(","):
            text = part.strip()
            if text:
                items.append(_item(len(items) + 1, text))
        if not items:
            raise InvalidSelection("Hotline-Agents names no agent.")
        return cls(items=tuple(items))

    def matches(self, namespace: str, name: str, labels: Mapping[str, str]) -> bool:
        """Any item matches; every agent when there are no items."""
        if self.items is None:
            return True
        return any(item.matches(namespace, name, labels) for item in self.items)


EVERY = Selection(items=None)


class AgentTool(BaseModel):
    """An agent as a tool: the tool's name and the card it stands for."""

    model_config = STRICT

    tool: str
    card: AgentCard
