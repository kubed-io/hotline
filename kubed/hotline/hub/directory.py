"""The directory: every agent a caller can reach, as cards (DOM-1 to DOM-3).

The configured agents, then the members (MBR-1). Reading it is async, and nothing else
builds a card.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Mapping
from typing import Literal

from ..backends import AgentEntry, BackendRegistry
from ..config import address, display
from ..domain import (
    EVERY,
    AgentCapabilities,
    AgentCard,
    AgentOffline,
    AgentSkill,
    AgentStatus,
    AgentTool,
    InvalidSelection,
    Selection,
    SelectionItem,
    UnknownAgent,
)
from .members import Member, Members

logger = logging.getLogger(__name__)

# The unknown-agent refusal, in Words' placeholders.
UNKNOWN_AGENT = (
    "Unknown agent '{agent}'. {where}: {listed}. Call {list_agents} to inspect."
)

# The longest name a tool may have.
MAX_TOOL = 64


class Directory:
    def __init__(self, backends: BackendRegistry, members: Members) -> None:
        self._backends = backends
        self._members = members

    def member_card(self, member: Member) -> AgentCard:
        """A member's card (MBR-1): its labels shown, and a ``mail`` skill, as mail is
        all a member takes."""
        record = member.record
        if not member.online or record.left:
            status: AgentStatus = "offline"
        else:
            status = record.status
        title = record.title or record.name
        description = (
            f"A live {record.harness} session." if record.harness else "A live session."
        )
        return AgentCard(
            namespace=record.namespace,
            name=record.name,
            title=title,
            description=description,
            kind="member",
            status=status,
            skills=[
                AgentSkill(
                    id="mail",
                    name=title,
                    description=description,
                )
            ],
            capabilities=AgentCapabilities(
                streaming=False, multi_turn=True, approvals=False
            ),
            labels=dict(record.labels),
        )

    def open_card(self, namespace: str, name: str) -> AgentCard:
        """The card of an ``open`` name nobody holds (MAIL-15): a member's, offline
        and with no labels, as mail to it waits for whoever joins."""
        description = "Nobody has joined this name yet; mail to it waits."
        return AgentCard(
            namespace=namespace,
            name=name,
            title=name,
            description=description,
            kind="member",
            status="offline",
            skills=[AgentSkill(id="mail", name=name, description=description)],
            capabilities=AgentCapabilities(
                streaming=False, multi_turn=True, approvals=False
            ),
        )

    def _card(self, entry: AgentEntry) -> AgentCard:
        """One configured agent's card (DOM-1 to DOM-3). Builds no backend."""
        resolved = self._backends.resolved(entry.name, entry.namespace)
        kind = self._backends.kind(entry.name, entry.namespace)
        title = entry.title or entry.name
        skills = entry.skills or [
            AgentSkill(id="default", name=title, description=entry.description)
        ]
        fields = type(resolved).model_fields
        return AgentCard(
            namespace=entry.namespace,
            name=entry.name,
            title=title,
            description=entry.description,
            kind=resolved.kind,
            status="online" if entry.enabled else "offline",
            skills=list(skills),
            capabilities=kind.capabilities.model_copy(update={"streaming": True}),
            metadata=(
                {"backend_streaming": resolved.stream} if "stream" in fields else {}
            ),
        )

    async def select(self, tenant: str, scope: Selection) -> list[AgentTool]:
        """The agents ``scope`` selects, each as a tool, in config order (MCP-23 to
        MCP-25). Every configured agent counts, whatever its status.

        Raises:
            InvalidSelection: two items name one agent's tool differently, or give
                two agents one tool name.
        """
        entries = list(self._backends.agents_in(tenant))
        if scope.items is None:
            matched = {i: [] for i in range(len(entries))}
        else:
            matched = {}
            for item in scope.items:
                namespace, name = address(item.selector)
                for i, entry in enumerate(entries):
                    if entry.namespace == namespace and name in ("*", entry.name):
                        matched.setdefault(i, []).append(item)
        aliases: dict[int, SelectionItem] = {}
        for item in scope.items or ():
            for i, entry in enumerate(entries):
                if item.alias is None or item not in matched.get(i, ()):
                    continue
                other = aliases.get(i)
                if other is not None and other.alias != item.alias:
                    shown = display(entry.namespace, entry.name)
                    raise InvalidSelection(
                        f"Hotline-Agents {item.named()} names '{shown}' again as "
                        f"'{item.alias}'; it is '{other.alias}' already."
                    )
                aliases.setdefault(i, item)
        chosen = sorted(matched) if scope.items is not None else range(len(entries))
        shared = Counter(entries[i].name for i in chosen if i not in aliases)
        # Each tool name, with the item that gives it (None for every agent).
        tools: list[tuple[int, str, SelectionItem | None]] = []
        for i in chosen:
            entry = entries[i]
            giver = aliases.get(i) or (matched[i][0] if matched[i] else None)
            if i in aliases:
                tool = aliases[i].alias or entry.name
            elif shared[entry.name] > 1:
                tool = f"{entry.namespace}__{entry.name}"
                if len(tool) > MAX_TOOL:
                    logger.warning(
                        "agent %s shares its name with another selected agent, and "
                        "%s is over 64 characters: give it an alias in Hotline-Agents",
                        display(entry.namespace, entry.name),
                        tool,
                    )
                    continue
            else:
                tool = entry.name
            tools.append((i, tool, giver))
        given: dict[str, SelectionItem | None] = {}
        for _, tool, giver in sorted(
            tools, key=lambda t: (t[2].position if t[2] else 0, t[0])
        ):
            if tool in given:
                first = given[tool]
                if giver is not None and first is not None:
                    raise InvalidSelection(
                        f"Hotline-Agents {giver.named()} gives the tool name "
                        f"'{tool}', which {first.named()} gives too."
                    )
            given.setdefault(tool, giver)
        return [
            AgentTool(tool=tool, card=self._card(entries[i])) for i, tool, _ in tools
        ]

    async def unknown(self, tenant: str, agent: str, scope: Selection) -> UnknownAgent:
        """The refusal for an address outside the directory, or outside ``scope``
        (MCP-9, MCP-24). The one place that writes its text."""
        shown = display(*address(agent))
        online = [
            display(card.namespace, card.name)
            for card in await self.cards(tenant, scope=scope, members=False)
        ]
        listed = ", ".join(online) or "none"
        if scope.items is None:
            where = "Available agents"
        else:
            where = "Available agents in this session's Hotline-Agents selection"
        return UnknownAgent.worded(
            UNKNOWN_AGENT, agent=shown, where=where, listed=listed
        )

    async def cards(
        self,
        tenant: str,
        *,
        status: AgentStatus | Literal["all"] = "online",
        kind: str | None = None,
        scope: Selection = EVERY,
        namespace: str | None = None,
        labels: Mapping[str, str] | None = None,
        members: bool = True,
    ) -> list[AgentCard]:
        """The cards that match: the configured agents in config order, then the
        members newest first. A ``scope`` with items selects configured agents only,
        and so does ``members=False``. Only ``namespace``'s are kept when it is
        given, and only those with every one of ``labels`` (a configured agent has
        none)."""
        if scope.items is None:
            cards = list(map(self._card, self._backends.agents_in(tenant)))
        else:
            cards = [chosen.card for chosen in await self.select(tenant, scope)]
        if members and scope.items is None and kind in (None, "member"):
            # A configured agent holds its address: a member record under it (written
            # by a direct-mode join that did not load the server's config) is hidden.
            held = {(a.namespace, a.name) for a in self._backends.agents_in(tenant)}
            cards += [
                self.member_card(m)
                for m in await self._members.roster(tenant)
                if (m.record.namespace, m.record.name) not in held
            ]
        wanted = labels or {}
        return [
            card
            for card in cards
            if status in ("all", card.status)
            and kind in (None, card.kind)
            and namespace in (None, card.namespace)
            and wanted.items() <= card.labels.items()
        ]

    async def card(
        self, tenant: str, agent: str, *, scope: Selection = EVERY
    ) -> AgentCard:
        """The card of the agent at the address ``agent``; a bare name is in
        ``default``.

        Raises:
            UnknownAgent: nothing in the directory, or in ``scope``, has that
                address.
        """
        namespace, name = address(agent)
        for card in await self.cards(tenant, status="all", scope=scope, members=False):
            if (card.namespace, card.name) == (namespace, name):
                return card
        if scope.items is None:
            found = await self._members.find(tenant, namespace, name)
            if found is not None and (found.record.namespace, found.record.name) == (
                namespace,
                name,
            ):
                return self.member_card(found)
            if found is None and await self._members.would_box(tenant, namespace, name):
                return self.open_card(namespace, name)
        raise await self.unknown(tenant, agent, scope)

    async def require(
        self, tenant: str, agent: str, *, scope: Selection = EVERY
    ) -> AgentCard:
        """``card(agent)``, for an agent that must take a message now (MCP-9). A
        member takes mail whether or not it is online (MAIL-3), so only a configured
        agent can be offline here.

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            AgentOffline: a configured agent is disabled.
        """
        card = await self.card(tenant, agent, scope=scope)
        if card.status == "offline" and card.kind != "member":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card
