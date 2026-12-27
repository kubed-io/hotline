"""The callers that are no name (MCP-37): the default caller of a request that names
none, on MCP and on A2A (A2A-8). Such a caller has no inbox, and can't send on MCP
(MCP-41); ``NOT_JOINED`` and ``NOT_LISTENER`` are the one home of MCP-41's words, which
``_me`` (MCP-40) shows too."""

from __future__ import annotations

# The caller of an MCP request that names none.
ANONYMOUS = "anonymous"
# The caller of an A2A request that names none (A2A-8).
A2A_ANONYMOUS = "a2a"
# The two, as addresses (``config.canonical``): a bare name is in ``default``.
NO_NAMES = frozenset({f"default/{ANONYMOUS}", f"default/{A2A_ANONYMOUS}"})
# MCP-41's refusal of a send, or an agent tool's, from a connection with no name, and
# ``a2a://agents/_me``'s ``text`` for one (MCP-40).
NOT_JOINED = (
    "This connection has not joined Hotline. Give its server entry a Hotline-Agent "
    "header (HOTLINE_AGENT over stdio), or the hotline plugin its agent option, "
    "with a name for this workspace, then reconnect."
)
# MCP-41's refusal of a request under a name a notifier covers from a caller that isn't
# its listener (MAIL-26), the same words on A2A, and ``_me``'s ``text`` for one.
NOT_LISTENER = (
    "This name belongs to the listener of a notifier that covers it. Give this "
    "connection a name of its own in its Hotline-Agent header (HOTLINE_AGENT over "
    "stdio), then reconnect. A listener is named by its subject: a2a://agents/_me "
    "shows yours in sender."
)
