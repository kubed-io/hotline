"""Live agents: agents that come and go, kept beside the configured ones (BCK-39).

Pure models. A source names the one namespace it claims, its tenants, the origins
its agents' credentials may go to (BCK-36), the networks its agents' strangers'
addresses may be in (BCK-37) and whether its agents tell who sends (BCK-38). A live
agent's text is a stranger's, so control and format characters and lone surrogates are
taken out and the text is cut as it is read.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    field_validator,
    model_validator,
)

from ..domain import EVERY, AgentSkill, Selection
from ..domain.tenant import SLUG
from .base import PARAM_KEY, AgentEntry
from .outbound import Origin

TITLE_MAX = 200
"""A title, a skill's ``id`` and ``name``, and a tag (BCK-39)."""
DESCRIPTION_MAX = 1000
"""A description, and a skill's (BCK-39)."""
SKILLS_MAX = 20
TAGS_MAX = 20

# U+2028 and U+2029, the line and paragraph separators, break a line as a newline does.
_SPACED = {"\t", "\n", "\r", "\u2028", "\u2029"}
# Control and format characters (BCK-39): a format one hides or reorders text. A
# lone surrogate (``Cs``) too: JSON can carry one, and no store write encodes it.
_TAKEN = frozenset({"Cc", "Cf", "Cs"})


def _is_slug(value: str) -> bool:
    return re.fullmatch(SLUG, value) is not None


@dataclass(frozen=True)
class LiveSource:
    """Where live agents come from: its name, the namespace it claims, its tenants
    (every tenant when None), the origins its agents' credentials may go to, the
    networks, as CIDRs, its agents' strangers' addresses may be in (BCK-37), its
    agents' ``sender`` setting (BCK-38), none when None, and which of its agents it
    takes, matched against ``<namespace>/<name>`` (CFG-24)."""

    name: str
    namespace: str
    tenants: tuple[str, ...] | None
    origins: tuple[Origin, ...]
    networks: tuple[str, ...] = ()
    sender: bool | None = None
    selection: Selection = EVERY

    def __post_init__(self) -> None:
        if not _is_slug(self.name):
            raise ValueError("a source's name must be a slug")
        if not _is_slug(self.namespace):
            raise ValueError("a source's namespace must be a slug")
        if self.namespace == "default":
            raise ValueError("a source never claims the namespace default")
        if self.tenants is not None and (
            not self.tenants or not all(_is_slug(t) for t in self.tenants)
        ):
            raise ValueError("a source's tenants must be slugs, and never empty")


@dataclass(frozen=True)
class LiveSources:
    """Every source: no two share a name or a namespace."""

    sources: tuple[LiveSource, ...] = ()

    def __post_init__(self) -> None:
        names: set[str] = set()
        namespaces: set[str] = set()
        for source in self.sources:
            if source.name in names:
                raise ValueError(f"two sources are named {source.name}")
            if source.namespace in namespaces:
                raise ValueError(f"two sources claim the namespace {source.namespace}")
            names.add(source.name)
            namespaces.add(source.namespace)

    def __iter__(self) -> Iterator[LiveSource]:
        return iter(self.sources)

    @property
    def namespaces(self) -> frozenset[str]:
        return frozenset(source.namespace for source in self.sources)

    def named(self, name: str) -> LiveSource:
        """Raises:
        KeyError: no source has the name.
        """
        for source in self.sources:
            if source.name == name:
                return source
        raise KeyError(name)


def _clean(text: Any, limit: int | None) -> Any:
    """Takes out every control and format character and lone surrogate (one of
    ``_SPACED`` becomes a space), then cuts to ``limit``, if any. Anything but
    text is left for the field to refuse."""
    if not isinstance(text, str):
        return text
    kept = "".join(
        " " if c in _SPACED else c
        for c in text
        if c in _SPACED or unicodedata.category(c) not in _TAKEN
    )
    return kept[:limit]


def _first(items: Any, limit: int) -> list[Any] | None:
    """The first ``limit`` of any iterable but text or a mapping, which pydantic's
    lax mode would take as a sequence; None for anything else."""
    if isinstance(items, (str, bytes, Mapping)) or not isinstance(items, Iterable):
        return None
    return list(itertools.islice(items, limit))


def _skill(skill: Any) -> Any:
    if isinstance(skill, AgentSkill):
        skill = skill.model_dump()
    if not isinstance(skill, Mapping):
        return skill
    # A key AgentSkill doesn't know is left out, as LiveAgent ignores its own: a set
    # a newer Hotline stored still loads (BCK-39).
    cut = {key: value for key, value in skill.items() if key in AgentSkill.model_fields}
    for key, limit in (
        ("id", TITLE_MAX),
        ("name", TITLE_MAX),
        ("description", DESCRIPTION_MAX),
    ):
        if key in cut:
            cut[key] = _clean(cut[key], limit)
    tags = _first(cut.get("tags"), TAGS_MAX)
    if tags is not None:
        cut["tags"] = [_clean(tag, TITLE_MAX) for tag in tags]
    return cut


class LiveAgent(BaseModel):
    """One live agent, as its source gave it (BCK-39). Its namespace and tenants are
    its source's. A key it doesn't know is ignored, so a set a newer Hotline stored
    still loads."""

    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True, frozen=True)

    name: str = Field(pattern=SLUG)
    title: str | None = None
    description: str = ""
    skills: tuple[AgentSkill, ...] = ()
    backend: str = Field(pattern=SLUG)
    params: dict[str, StrictStr] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def _params_keys_are_placeholder_keys(
        cls, params: dict[str, str]
    ) -> dict[str, str]:
        """Names no key: a stranger's text is never echoed."""
        if not all(re.fullmatch(PARAM_KEY, key) for key in params):
            raise ValueError("a params key must be letters, digits or underscores")
        return params

    @model_validator(mode="before")
    @classmethod
    def _a_strangers_text(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        cut = dict(data)
        if "title" in cut:
            title = _clean(cut["title"], TITLE_MAX)
            cut["title"] = title or None
        if "description" in cut:
            cut["description"] = _clean(cut["description"], DESCRIPTION_MAX)
        skills = _first(cut.get("skills"), SKILLS_MAX)
        if skills is not None:
            cut["skills"] = [_skill(s) for s in skills]
        params = cut.get("params")
        if isinstance(params, Mapping):
            cut["params"] = {key: _clean(value, None) for key, value in params.items()}
        return cut


def entry_of(source: LiveSource, agent: LiveAgent) -> AgentEntry:
    """The agent as an entry: its source's namespace and tenants, enabled, no accept
    list, and its source's ``sender`` as its own setting when the source has one
    (BCK-38, BCK-39)."""
    return AgentEntry(
        name=agent.name,
        title=agent.title,
        description=agent.description,
        namespace=source.namespace,
        backend=agent.backend,
        tenants=None if source.tenants is None else list(source.tenants),
        params=dict(agent.params),
        skills=list(agent.skills),
        settings={} if source.sender is None else {"sender": source.sender},
    )
