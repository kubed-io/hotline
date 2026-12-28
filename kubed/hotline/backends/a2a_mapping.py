"""What the ``a2a`` backend says of another server's answers: its texts, word for word
from BCK-24 to BCK-26."""

from __future__ import annotations

# BCK-24: a card with no interface Hotline speaks. {offered} lists each binding and
# version the card offered, or "none".
NO_INTERFACE = (
    "the agent's card offers no A2A 1.0 JSON-RPC interface (offered: {offered})"
)
# BCK-24: a card never read, for any answer that is not a card.
CARD_UNREAD = "the agent's card could not be read"
