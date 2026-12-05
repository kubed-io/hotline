"""Which agents a session is scoped to: the ``Hotline-Agents`` header (MCP-23).

Only the grammar is checked here. A selector is kept as written: the directory splits
it with ``config.address()``, which also splits ``ns/*`` into ``("ns", "*")``.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

from .cards import AgentCard
from .errors import InvalidSelection

STRICT = ConfigDict(extra="forbid", frozen=True)

# ``backends.base.SLUG`` without its anchors; a test holds the two equal.
SLUG_PART = r"[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?"

_ITEM = re.compile(
    rf"^(?:(?P<alias>{SLUG_PART})=)?"
    rf"(?P<selector>(?:{SLUG_PART}/)?{SLUG_PART}|(?P<wildcard>{SLUG_PART}/\*))$"
)

# An item that is safe to quote: no control character, no huge value.
_QUOTABLE = re.compile(r"^[A-Za-z0-9_./*=-]{1,200}$")


class SelectionItem(BaseModel):
    model_config = STRICT

    position: int
    text: str
    alias: str | None
    selector: str

    def named(self) -> str:
        """The item as a refusal names it: quoted only when that is safe."""
        if _QUOTABLE.match(self.text):
            return f"item {self.position} '{self.text}'"
        return f"item {self.position}"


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
            if not text:
                continue
            position = len(items) + 1
            match = _ITEM.match(text)
            if match is None:
                named = SelectionItem(
                    position=position, text=text, alias=None, selector=text
                ).named()
                raise InvalidSelection(
                    f"Hotline-Agents {named} must be [alias=]name, "
                    "[alias=]namespace/name or namespace/*."
                )
            alias = match["alias"]
            if alias is not None and match["wildcard"] is not None:
                named = SelectionItem(
                    position=position, text=text, alias=alias, selector=text
                ).named()
                raise InvalidSelection(
                    f"Hotline-Agents {named} can't give an alias to namespace/*."
                )
            items.append(
                SelectionItem(
                    position=position,
                    text=text,
                    alias=alias,
                    selector=match["selector"],
                )
            )
        if not items:
            raise InvalidSelection("Hotline-Agents names no agent.")
        return cls(items=tuple(items))


EVERY = Selection(items=None)


class AgentTool(BaseModel):
    """An agent as a tool: the tool's name and the card it stands for."""

    model_config = STRICT

    tool: str
    card: AgentCard
