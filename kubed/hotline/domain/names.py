"""The callers that are no name (MCP-37): the default caller of a request that names
none, on MCP and on A2A (A2A-8). Such a caller has no inbox, and can't send on MCP
(MCP-41)."""

from __future__ import annotations

# The caller of an MCP request that names none.
ANONYMOUS = "anonymous"
# The caller of an A2A request that names none (A2A-8).
A2A_ANONYMOUS = "a2a"
# The two, as addresses (``config.canonical``): a bare name is in ``default``.
NO_NAMES = frozenset({f"default/{ANONYMOUS}", f"default/{A2A_ANONYMOUS}"})
