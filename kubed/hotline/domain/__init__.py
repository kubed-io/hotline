"""The model every backend is normalized into, shaped on A2A 1.0.

Pure pydantic: no I/O, no ``kubed.mcp``, but for ``identity``, which imports
``config`` for its addresses and so isn't re-exported here. How a type is stored is
the hub's, and how it is written on a wire is each surface's.
"""

from __future__ import annotations

from .cards import AgentCapabilities, AgentCard, AgentSkill, AgentStatus
from .commands import Delivery, RefuseRequest, SendRequest, TaskQuery
from .content import (
    Artifact,
    DataPart,
    Message,
    Part,
    PendingInput,
    TextPart,
    agent_message,
)
from .errors import (
    MCP_WORDS,
    AgentOffline,
    BadSignature,
    BodyTooLarge,
    ContextNotFound,
    EventsOff,
    Given,
    HotlineError,
    InvalidRequest,
    InvalidSelection,
    NoScheduler,
    NotAccepted,
    NotListener,
    TaskNotAcceptingInput,
    TaskNotCancelable,
    TaskNotFound,
    TaskTerminal,
    UnknownAgent,
    WatchStopped,
    Words,
)
from .ids import new_id, utc_now
from .names import A2A_ANONYMOUS, ANONYMOUS, NO_NAMES, NOT_JOINED, NOT_LISTENER
from .notifications import Notification, NotificationSeries, Sender
from .records import (
    ContextRecord,
    InboxRecord,
    ListenGrant,
    Person,
    TaskPage,
    TaskRecord,
)
from .selection import (
    EVERY,
    AgentTool,
    NameCondition,
    Selection,
    SelectionItem,
    accepts_of,
    addresses_of,
)
from .states import (
    A2A_STATE,
    INTERRUPTED_STATES,
    MCP_TASK_STATUS,
    TERMINAL_STATES,
    TaskState,
)
from .tenant import (
    BAD_TENANT,
    DEFAULT_TENANT,
    slug_refusal,
    tenant_key,
    tenant_slug,
    topic,
)

__all__ = [
    "A2A_ANONYMOUS",
    "A2A_STATE",
    "ANONYMOUS",
    "BAD_TENANT",
    "DEFAULT_TENANT",
    "EVERY",
    "INTERRUPTED_STATES",
    "MCP_TASK_STATUS",
    "MCP_WORDS",
    "NOT_JOINED",
    "NOT_LISTENER",
    "NO_NAMES",
    "TERMINAL_STATES",
    "AgentCapabilities",
    "AgentCard",
    "AgentOffline",
    "AgentSkill",
    "AgentStatus",
    "AgentTool",
    "Artifact",
    "BadSignature",
    "BodyTooLarge",
    "ContextNotFound",
    "ContextRecord",
    "DataPart",
    "Delivery",
    "EventsOff",
    "Given",
    "HotlineError",
    "InboxRecord",
    "InvalidRequest",
    "InvalidSelection",
    "ListenGrant",
    "Message",
    "NameCondition",
    "NoScheduler",
    "NotAccepted",
    "NotListener",
    "Notification",
    "NotificationSeries",
    "Part",
    "PendingInput",
    "Person",
    "RefuseRequest",
    "Selection",
    "SelectionItem",
    "SendRequest",
    "Sender",
    "TaskNotAcceptingInput",
    "TaskNotCancelable",
    "TaskNotFound",
    "TaskPage",
    "TaskQuery",
    "TaskRecord",
    "TaskState",
    "TaskTerminal",
    "TextPart",
    "UnknownAgent",
    "WatchStopped",
    "Words",
    "accepts_of",
    "addresses_of",
    "agent_message",
    "new_id",
    "slug_refusal",
    "tenant_key",
    "tenant_slug",
    "topic",
    "utc_now",
]
