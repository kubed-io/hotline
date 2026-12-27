"""Task states, and how each is written on every wire (DOM-4)."""

from __future__ import annotations

from enum import StrEnum


class TaskState(StrEnum):
    """A task's state, as the domain and Hotline's own JSON write it."""

    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input_required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


TERMINAL_STATES: frozenset[TaskState] = frozenset(
    {
        TaskState.COMPLETED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.REJECTED,
    }
)
# A waiter returns on these too: the task needs the caller before it can go on.
INTERRUPTED_STATES: frozenset[TaskState] = frozenset({TaskState.INPUT_REQUIRED})

# A2A 1.0's spelling. CANCELED has one L there.
A2A_STATE: dict[TaskState, str] = {
    TaskState.SUBMITTED: "TASK_STATE_SUBMITTED",
    TaskState.WORKING: "TASK_STATE_WORKING",
    TaskState.INPUT_REQUIRED: "TASK_STATE_INPUT_REQUIRED",
    TaskState.COMPLETED: "TASK_STATE_COMPLETED",
    TaskState.FAILED: "TASK_STATE_FAILED",
    TaskState.CANCELLED: "TASK_STATE_CANCELED",
    TaskState.REJECTED: "TASK_STATE_REJECTED",
}

# The MCP tasks extension's ``status`` (SEP-2663), which has no ``submitted``.
MCP_TASK_STATUS: dict[TaskState, str] = {
    TaskState.SUBMITTED: "working",
    TaskState.WORKING: "working",
    TaskState.INPUT_REQUIRED: "input_required",
    TaskState.COMPLETED: "completed",
    TaskState.FAILED: "failed",
    TaskState.CANCELLED: "cancelled",
    TaskState.REJECTED: "failed",
}
