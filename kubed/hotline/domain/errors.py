"""What the hub refuses, by type. Each front door maps the types to its own wire.

The message is safe for a caller: it never carries a URL's userinfo or a token
(MCP-22). The MCP surface raises it as a ``ToolError`` with the same text, and the
A2A surface looks the type up in ``a2a.errors.CODES``.
"""

from __future__ import annotations


class HotlineError(Exception):
    """A request the hub refuses. Its text is written for the caller."""


class InvalidRequest(HotlineError):
    """The arguments don't make a request: neither a message nor a decision, a
    decision with no task, an input that isn't pending."""


class InvalidSelection(InvalidRequest):
    """The ``Hotline-Agents`` header doesn't follow the grammar (MCP-23)."""


class UnknownAgent(HotlineError):
    """No agent of that name is in the directory."""


class AgentOffline(HotlineError):
    """The agent is disabled, or its session is gone."""


class TaskNotFound(HotlineError):
    """No such task, or it is another caller's: the two read the same."""


class ContextNotFound(HotlineError):
    """No such conversation for this caller and agent."""


class ContextBusy(HotlineError):
    """The conversation's latest task is still working or waiting on an input."""


class TaskNotAcceptingInput(HotlineError):
    """The task is terminal or working, so it takes no message and no decision."""


class DecisionRequired(HotlineError):
    """The task waits on a pending input, so it takes only a decision."""


class TaskNotCancelable(HotlineError):
    """The task is already terminal."""
