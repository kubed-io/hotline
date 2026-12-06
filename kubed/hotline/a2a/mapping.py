"""The domain, as A2A 1.0's wire: an agent's card (A2A-5)."""

from __future__ import annotations

from ..domain import AgentCard
from . import wire


def card_of(card: AgentCard, *, base_url: str, version: str) -> wire.AgentCard:
    """The A2A Agent Card of a directory card. Its interface is always the namespaced
    endpoint under ``base_url``, and the domain card's ``metadata`` never reaches the
    wire."""
    return wire.AgentCard(
        name=card.title,
        description=card.description,
        version=version,
        supported_interfaces=[
            wire.AgentInterface(
                url=f"{base_url}/agents/{card.namespace}/{card.name}/a2a"
            )
        ],
        capabilities=wire.AgentCapabilities(streaming=True, push_notifications=False),
        skills=[
            wire.AgentSkill(
                id=skill.id,
                name=skill.name,
                description=skill.description,
                tags=list(skill.tags),
            )
            for skill in card.skills
        ],
    )
