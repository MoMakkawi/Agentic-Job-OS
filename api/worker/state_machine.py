"""Explicit execution lifecycle states and strict transition validation."""

from __future__ import annotations

from enum import Enum

from api.exceptions.errors import ConflictError


class ExecutionStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"


ALLOWED_TRANSITIONS: dict[ExecutionStatus, frozenset[ExecutionStatus]] = {
    ExecutionStatus.QUEUED: frozenset({ExecutionStatus.RUNNING, ExecutionStatus.CANCELLED}),
    ExecutionStatus.RUNNING: frozenset(
        {
            ExecutionStatus.COMPLETED,
            ExecutionStatus.FAILED,
            ExecutionStatus.CANCEL_REQUESTED,
        }
    ),
    ExecutionStatus.CANCEL_REQUESTED: frozenset(
        {
            ExecutionStatus.CANCELLED,
            ExecutionStatus.COMPLETED,
            ExecutionStatus.FAILED,
        }
    ),
    ExecutionStatus.COMPLETED: frozenset(),
    ExecutionStatus.FAILED: frozenset(),
    ExecutionStatus.CANCELLED: frozenset(),
}

TERMINAL_STATES: frozenset[ExecutionStatus] = frozenset(
    {
        ExecutionStatus.COMPLETED,
        ExecutionStatus.FAILED,
        ExecutionStatus.CANCELLED,
    }
)

ACTIVE_STATES: frozenset[ExecutionStatus] = frozenset(
    {
        ExecutionStatus.QUEUED,
        ExecutionStatus.RUNNING,
        ExecutionStatus.CANCEL_REQUESTED,
    }
)


def parse_execution_status(value: str | ExecutionStatus) -> ExecutionStatus:
    if isinstance(value, ExecutionStatus):
        return value
    return ExecutionStatus(str(value).strip().lower())


def validate_transition(
    current: str | ExecutionStatus,
    target: str | ExecutionStatus,
) -> None:
    """Raise ConflictError if moving from `current` to `target` is not allowed."""
    cur = parse_execution_status(current)
    tgt = parse_execution_status(target)
    if tgt not in ALLOWED_TRANSITIONS[cur]:
        raise ConflictError(
            "INVALID_STATE_TRANSITION",
            f"Cannot transition execution from '{cur.value}' to '{tgt.value}'.",
            details={"current_status": cur.value, "target_status": tgt.value},
        )
