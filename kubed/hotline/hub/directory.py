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
    NotAccepted,
    Selection,
    SelectionItem,
    UnknownAgent,
    WakeRecord,
    WakeState,
    WakeView,
    accepts_of,
)
from .members import Member, Members

logger = logging.getLogger(__name__)

# The unknown-agent refusal, in Words' placeholders.
UNKNOWN_AGENT = "Unknown agent '{agent}'. {where}: {listed}. {inspect} to inspect."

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
            wake=None if member.wake is None else WakeView.of(member.wake),
            accepts=record.accepts,
            given_title=record.title,
        )

    def open_card(
        self, namespace: str, name: str, wake: WakeRecord | None = None
    ) -> AgentCard:
        """The card of an ``open`` name nobody holds (MAIL-15): a member's, offline
        and with no labels, as mail to it waits for whoever joins. ``wake`` is the
        box's, when it has one (MAIL-8)."""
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
            wake=None if wake is None else WakeView.of(wake),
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
            accepts=entry.accepts,
            given_title=title,
            metadata=(
                {"backend_streaming": resolved.stream} if "stream" in fields else {}
            ),
        )

    async def _chosen(
        self, tenant: str, scope: Selection, *, members: bool = True
    ) -> list[tuple[AgentCard, list[SelectionItem]]]:
        """The candidates ``scope`` selects, each with the items that select it, in
        item order (MCP-23, MCP-24). With no selection, only the configured agents,
        and no item. With items: the configured agents in config order, then the
        members newest first, whatever their presence; then the open card of each
        exact item that is neither and takes mail (MAIL-4). A glob or a label never
        selects an open name nobody holds."""
        configured = list(self._backends.agents_in(tenant))
        cards = list(map(self._card, configured))
        if scope.items is None:
            return [(card, []) for card in cards]
        held = {(a.namespace, a.name) for a in configured}
        roster: list[Member] = await self._members.roster(tenant) if members else []
        # A configured agent holds its address: a member record under it (written by
        # a direct-mode join that did not load the server's config) is hidden.
        cards += [
            self.member_card(m)
            for m in roster
            if (m.record.namespace, m.record.name) not in held
        ]
        chosen = []
        for card in cards:
            given = [
                item
                for item in scope.items
                if item.matches(card.namespace, card.name, card.labels)
            ]
            if given:
                chosen.append((card, given))
        known = {(c.namespace, c.name) for c in cards}
        known |= {(m.record.namespace, m.record.name) for m in roster}
        opened: dict[tuple[str, str], list[SelectionItem]] = {}
        for item in scope.items:
            if item.exact is None:
                continue
            where = address(item.exact)
            if where not in known and await self._members.would_box(tenant, *where):
                opened.setdefault(where, []).append(item)
        chosen += [
            (self.open_card(*where, await self._members.wake_of(tenant, *where)), given)
            for where, given in opened.items()
        ]
        return chosen

    async def _candidates(
        self, tenant: str, scope: Selection, *, members: bool = True
    ) -> list[AgentCard]:
        """The cards ``scope`` selects (``_chosen``), without their items. Under a
        selection, an agent ``select`` leaves out of the listing (its renamed tool is
        over 64 characters) is out here too (MCP-25). A clash is not refused here:
        only ``select`` refuses one, and a door that must (MCP-23) calls it first."""
        chosen = await self._chosen(tenant, scope, members=members)
        if scope.items is None:
            return [card for card, _ in chosen]
        listed = {i for i, _, _ in self._named(chosen, strict=False)}
        return [card for i, (card, _) in enumerate(chosen) if i in listed]

    async def select(self, tenant: str, scope: Selection) -> list[AgentTool]:
        """The agents ``scope`` selects, each as a tool, configured agents first
        (MCP-23 to MCP-25). Whatever their status counts. With no selection, the
        configured agents only; any item reaches the members too.

        A tool is its alias, else its name. A non-aliased tool another shares a name
        with, or that an alias takes, is ``<namespace>__<name>`` when a glob or label
        gives it, so a member joining never breaks a selection.

        Raises:
            InvalidSelection: two items name one agent's tool differently, or two
                exact items give two agents one tool name.
        """
        chosen = await self._chosen(tenant, scope)
        return [
            AgentTool(tool=tool, card=chosen[i][0])
            for i, tool, _ in self._named(chosen, strict=True)
        ]

    @staticmethod
    def _named(
        chosen: list[tuple[AgentCard, list[SelectionItem]]], *, strict: bool
    ) -> list[tuple[int, str, SelectionItem | None]]:
        """Each listed agent's index in ``chosen``, tool name and giving item. An
        agent whose renamed tool is over 64 characters is left out. ``strict``
        refuses the clashes ``select`` documents; otherwise the first alias and
        first giver stand."""
        aliases: dict[int, SelectionItem] = {}
        for i, (card, given) in enumerate(chosen):
            for item in given:
                if item.alias is None:
                    continue
                other = aliases.get(i)
                if strict and other is not None and other.alias != item.alias:
                    shown = display(card.namespace, card.name)
                    raise InvalidSelection(
                        f"Hotline-Agents {item.named()} names '{shown}' again as "
                        f"'{item.alias}'; it is '{other.alias}' already."
                    )
                aliases.setdefault(i, item)
        taken = {item.alias for item in aliases.values()}
        shared = Counter(
            card.name for i, (card, _) in enumerate(chosen) if i not in aliases
        )
        # Each tool name, with the item that gives it (None for every agent). An
        # exact item gives its agent's name whatever else shares it.
        tools: list[tuple[int, str, SelectionItem | None]] = []
        for i, (card, given) in enumerate(chosen):
            giver = aliases.get(i) or next(
                (g for g in given if g.exact), given[0] if given else None
            )
            if i in aliases:
                tool = aliases[i].alias or card.name
            elif (shared[card.name] > 1 or card.name in taken) and (
                giver is None or giver.exact is None
            ):
                tool = f"{card.namespace}__{card.name}"
                if len(tool) > MAX_TOOL:
                    if strict:
                        logger.warning(
                            "agent %s shares its name with another selected agent, "
                            "and %s is over 64 characters: give it an alias in "
                            "Hotline-Agents",
                            display(card.namespace, card.name),
                            tool,
                        )
                    continue
            else:
                tool = card.name
            tools.append((i, tool, giver))
        if strict:
            given_by: dict[str, SelectionItem | None] = {}
            for _, tool, giver in sorted(
                tools, key=lambda t: (t[2].position if t[2] else 0, t[0])
            ):
                if tool in given_by:
                    first = given_by[tool]
                    if giver is not None and first is not None:
                        raise InvalidSelection(
                            f"Hotline-Agents {giver.named()} gives the tool name "
                            f"'{tool}', which {first.named()} gives too."
                        )
                given_by.setdefault(tool, giver)
        return tools

    async def _labels_of(self, tenant: str, caller: str) -> dict[str, str]:
        """The labels of the member at ``caller``'s address: none for an address a
        configured agent holds, a member that has left, or no member (TNT-13)."""
        namespace, name = address(caller)
        if any(
            (a.namespace, a.name) == (namespace, name)
            for a in self._backends.agents_in(tenant)
        ):
            return {}
        found = await self._members.find(tenant, namespace, name)
        if found is None or found.record.left:
            return {}
        return dict(found.record.labels)

    async def _accepting(
        self,
        tenant: str,
        cards: list[AgentCard],
        caller: str,
        *,
        bound: bool = False,
    ) -> list[AgentCard]:
        """The cards whose ``accepts`` take ``caller`` (TNT-13): by its address, and
        by its labels only when ``bound`` says a key and token proved the member. The
        labels are read once, and only when a card has an ``accepts``."""
        namespace, name = address(caller)
        labels: dict[str, str] | None = None
        kept = []
        for card in cards:
            if card.accepts is None:
                kept.append(card)
                continue
            if labels is None:
                labels = await self._labels_of(tenant, caller) if bound else {}
            if accepts_of(card.accepts).matches(namespace, name, labels):
                kept.append(card)
        return kept

    async def unknown(
        self,
        tenant: str,
        agent: str,
        scope: Selection,
        *,
        caller: str | None = None,
        bound: bool = False,
        error: type[UnknownAgent] = UnknownAgent,
    ) -> UnknownAgent:
        """The refusal for an address outside the directory, or outside ``scope``
        (MCP-9, MCP-24). The one place that writes its text. For a ``caller``, the
        agents it lists leave out those whose ``accepts`` refuse it (TNT-13), so a
        refusal and a ghost list the same agents."""
        shown = display(*address(agent))
        # Under a selection, the selected members are agents too (MCP-24).
        cards = await self.cards(tenant, scope=scope, members=scope.items is not None)
        if caller is not None:
            cards = await self._accepting(tenant, cards, caller, bound=bound)
        online = [display(card.namespace, card.name) for card in cards]
        listed = ", ".join(online) or "none"
        if scope.items is None:
            where = "Available agents"
        else:
            where = "Available agents in this session's Hotline-Agents selection"
        return error.worded(UNKNOWN_AGENT, agent=shown, where=where, listed=listed)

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
        wake: WakeState | None = None,
    ) -> list[AgentCard]:
        """The cards that match: the configured agents in config order, then the
        members newest first. A ``scope`` with items selects among them (an open
        name too, when an exact item names it); ``members=False`` leaves out the
        roster's members. Only ``namespace``'s are kept when it is
        given, and only those with every one of ``labels`` (a configured agent has
        none). With ``wake``, only the cards in that wake state are kept, and with no
        selection the open boxes nobody holds that have one follow the members
        (HTTP-2): they are listed only here."""
        cards = await self._candidates(tenant, scope, members=members)
        if members and scope.items is None and kind in (None, "member"):
            # A configured agent holds its address: a member record under it (written
            # by a direct-mode join that did not load the server's config) is hidden.
            held = {(a.namespace, a.name) for a in self._backends.agents_in(tenant)}
            roster = await self._members.roster(tenant)
            cards += [
                self.member_card(m)
                for m in roster
                if (m.record.namespace, m.record.name) not in held
            ]
            if wake is not None:
                known = {m.record.member_key for m in roster}
                cards += [
                    self.open_card(*address(w.agent), w)
                    for w in await self._members.wake_boxes(tenant, known=known)
                    if address(w.agent) not in held
                ]
        wanted = labels or {}
        return [
            card
            for card in cards
            if (wake is None or (card.wake is not None and card.wake.state == wake))
            and status in ("all", card.status)
            and kind in (None, card.kind)
            and namespace in (None, card.namespace)
            and wanted.items() <= card.labels.items()
        ]

    async def card(
        self,
        tenant: str,
        agent: str,
        *,
        scope: Selection = EVERY,
        caller: str | None = None,
        bound: bool = False,
    ) -> AgentCard:
        """The card of the agent at the address ``agent``; a bare name is in
        ``default``. ``caller`` only words the refusal (``unknown``): the card is
        returned whoever asks, so discovery is not narrowed by ``accepts``.

        Raises:
            UnknownAgent: nothing in the directory, or in ``scope``, has that
                address.
        """
        namespace, name = address(agent)
        for card in await self._candidates(tenant, scope):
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
        raise await self.unknown(tenant, agent, scope, caller=caller, bound=bound)

    async def require(
        self,
        tenant: str,
        agent: str,
        *,
        scope: Selection = EVERY,
        caller: str | None = None,
        bound: bool = False,
    ) -> AgentCard:
        """``card(agent)``, for an agent that must take a message now (MCP-9). A
        member takes mail whether or not it is online (MAIL-3), so only a configured
        agent can be offline here.

        With a ``caller``, an agent whose ``accepts`` leave it out is refused as
        ``NotAccepted``, with the text of an agent that is not there (TNT-13). That
        comes before the offline check, so a disabled agent does not tell.

        Raises:
            UnknownAgent: as ``card``; its text lists the agents there are.
            NotAccepted: the agent's ``accepts`` refuse ``caller``.
            AgentOffline: a configured agent is disabled.
        """
        card = await self.card(tenant, agent, scope=scope, caller=caller, bound=bound)
        if caller is not None and not await self._accepting(
            tenant, [card], caller, bound=bound
        ):
            raise await self.unknown(
                tenant, agent, scope, caller=caller, bound=bound, error=NotAccepted
            )
        if card.status == "offline" and card.kind != "member":
            raise AgentOffline(
                f"Agent '{display(card.namespace, card.name)}' is currently offline."
            )
        return card
