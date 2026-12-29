"""What the hub refuses, by type. Each front door maps the types to its own wire.

The message is safe for a caller: it never carries a URL's userinfo or a token
(MCP-22). The MCP surface raises it as a ``ToolError`` with the same text, and the
A2A surface looks the type up in ``a2a.errors.CODES``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Self


@dataclass(frozen=True)
class Words:
    """How a door names what a refusal mentions."""

    send: str  # the send operation
    task_id: str
    context_id: str
    inputs: str  # the answers to a task's pending inputs
    inspect: str  # how to inspect the agents: an imperative
    # the unselected unknown-agent refusal's end: that inboxes take mail too, and
    # where to see them all
    unlisted: str
    page_token: str
    given: str  # an argument with its value: "{name}" and "{value}"
    # Two arguments of MCP's alone (MAIL-43, MAIL-44): no other door can send one.
    needs_answer: str = "needs_answer"
    also_answers: str = "also_answers"


@dataclass(frozen=True)
class Given:
    """A value shown with its argument's name: ``arg`` is a ``Words`` field."""

    arg: str
    value: str


MCP_WORDS = Words(
    send="send_message",
    task_id="task_id",
    context_id="context_id",
    inputs="inputs",
    inspect="Read a2a://agents/_index.md",
    unlisted=(
        "Chats' inboxes take mail too. Read a2a://agents/_index.md to see them all."
    ),
    page_token="page_token",
    given="{name}='{value}'",
)


class WatchStopped(Exception):
    """The bus closed under a wait on a task, as the server stops, and no change will
    end it now. Not a ``HotlineError``: it refuses nothing, and each caller of a
    wait decides what it means. Only ``TaskRecords.wait`` raises it."""


class HotlineError(Exception):
    """A request the hub refuses. Its text is written for the caller.

    ``HotlineError(text)`` is a plain text, the same on every door. ``worded`` builds
    one from a template that names arguments and tools in ``Words``' placeholders:
    ``str()`` renders it in MCP's words, and ``text_for`` in a door's own."""

    _template: str | None = None
    _values: dict[str, str | Given] = {}  # noqa: RUF012 - never mutated

    @classmethod
    def worded(cls, template: str, /, **values: str | Given) -> Self:
        """An error whose text is ``template``, with ``values`` substituted as they
        are, never parsed: a client's ``{0}`` reads as it is."""
        error = cls(_render(template, values, MCP_WORDS))
        error._template = template
        error._values = values
        return error

    def text_for(self, words: Words) -> str:
        """The text in ``words``: a plain text unchanged."""
        if self._template is None:
            return str(self)
        return _render(self._template, self._values, words)


def _render(template: str, values: dict[str, str | Given], words: Words) -> str:
    shown = {
        name: (
            words.given.format(name=getattr(words, v.arg), value=v.value)
            if isinstance(v, Given)
            else v
        )
        for name, v in values.items()
    }
    return template.format_map({**asdict(words), **shown})


class InvalidRequest(HotlineError):
    """The arguments don't make a request: neither a message nor inputs, inputs with
    no task, an input that isn't pending, a value its input doesn't take."""


class InvalidSelection(InvalidRequest):
    """The ``Hotline-Agents`` header doesn't follow the grammar (MCP-23)."""


class UnknownAgent(HotlineError):
    """No agent of that name is in the directory."""


class NotAccepted(UnknownAgent):
    """The agent's ``accepts`` leaves the caller out. It reads as ``UnknownAgent``,
    with the text of an agent that is not there (TNT-13); only the code that must
    tell the two apart tests for it."""


class NotListener(HotlineError):
    """A request under a name a notifier covers, from a caller that isn't its
    ``listener`` (MAIL-26). Its text is MCP-41's ``NOT_LISTENER``."""


class AgentOffline(HotlineError):
    """The agent is disabled, or its session is gone."""


class TaskNotFound(HotlineError):
    """No such task, or it is another caller's: the two read the same."""


class ContextNotFound(HotlineError):
    """No such conversation for this caller and agent."""


class TaskNotAcceptingInput(HotlineError):
    """The task is terminal or working, so it takes no message and no inputs."""


class TaskTerminal(TaskNotAcceptingInput):
    """The task is terminal: it will never take input again."""


class TaskNotCancelable(HotlineError):
    """The task is already terminal."""


class NoScheduler(HotlineError):
    """Docket isn't there: it resolves only while a server serves, so a turn or an
    expiry can't be scheduled. A send that needs one is refused before anything is
    written."""


class EventsOff(HotlineError):
    """The backend takes no events: no backends entry of that name, one without an
    ``events_secret``, or a kind that reads no event (BCK-35)."""


class BodyTooLarge(HotlineError):
    """An event's body is over the route's limit, 1 MiB (HTTP-7): refused before
    its signature is checked or anything is stored."""


class BadSignature(HotlineError):
    """An event's Standard Webhooks signature is missing, wrong or stale (BCK-35)."""
