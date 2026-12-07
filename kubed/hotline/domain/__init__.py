"""The model every backend is normalized into, shaped on A2A 1.0.

Pure pydantic: no I/O, no ``kubed.mcp``. How a type is stored is the hub's, and how
it is written on a wire is each surface's.
"""

from __future__ import annotations

from .cards import AgentCapabilities, AgentCard, AgentSkill, AgentStatus
from .commands import Decision, SendRequest, TaskQuery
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
    ContextBusy,
    ContextNotFound,
    DecisionRequired,
    Given,
    HotlineError,
    InvalidRequest,
    InvalidSelection,
    MemberForbidden,
    MemberNotFound,
    NameTaken,
    TaskNotAcceptingInput,
    TaskNotCancelable,
    TaskNotFound,
    TaskTerminal,
    UnknownAgent,
    WatchStopped,
    Words,
)
from .ids import new_id, utc_now
from .members import (
    Heartbeat,
    Joined,
    MemberRecord,
    MemberStatus,
    Registration,
    hash_token,
    new_token,
    slug_of,
    token_matches,
)
from .records import ContextRecord, TaskPage, TaskRecord
from .selection import EVERY, AgentTool, Selection, SelectionItem
from .states import (
    A2A_STATE,
    INTERRUPTED_STATES,
    MCP_TASK_STATUS,
    TERMINAL_STATES,
    TaskState,
)

__all__ = [
    "A2A_STATE",
    "EVERY",
    "INTERRUPTED_STATES",
    "MCP_TASK_STATUS",
    "MCP_WORDS",
    "TERMINAL_STATES",
    "AgentCapabilities",
    "AgentCard",
    "AgentOffline",
    "AgentSkill",
    "AgentStatus",
    "AgentTool",
    "Artifact",
    "ContextBusy",
    "ContextNotFound",
    "ContextRecord",
    "DataPart",
    "Decision",
    "DecisionRequired",
    "Given",
    "Heartbeat",
    "HotlineError",
    "InvalidRequest",
    "InvalidSelection",
    "Joined",
    "MemberForbidden",
    "MemberNotFound",
    "MemberRecord",
    "MemberStatus",
    "Message",
    "NameTaken",
    "Part",
    "PendingInput",
    "Registration",
    "Selection",
    "SelectionItem",
    "SendRequest",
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
    "agent_message",
    "hash_token",
    "new_id",
    "new_token",
    "slug_of",
    "token_matches",
    "utc_now",
]
