from __future__ import annotations

from typing import Final


RunStatus = str

STATUS_QUEUED: Final[RunStatus] = "queued"
STATUS_RUNNING: Final[RunStatus] = "running"
STATUS_STREAMING: Final[RunStatus] = "streaming"
STATUS_DONE: Final[RunStatus] = "done"
STATUS_FAILED: Final[RunStatus] = "failed"
STATUS_CANCELLED: Final[RunStatus] = "cancelled"
STATUS_TIMED_OUT: Final[RunStatus] = "timed_out"

TERMINAL_STATUSES: Final[set[RunStatus]] = {
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_CANCELLED,
    STATUS_TIMED_OUT,
}

ALLOWED_TRANSITIONS: Final[dict[RunStatus, set[RunStatus]]] = {
    STATUS_QUEUED: {STATUS_RUNNING, STATUS_CANCELLED, STATUS_TIMED_OUT},
    STATUS_RUNNING: {STATUS_STREAMING, STATUS_FAILED, STATUS_CANCELLED, STATUS_TIMED_OUT},
    STATUS_STREAMING: {STATUS_DONE, STATUS_FAILED, STATUS_CANCELLED, STATUS_TIMED_OUT},
    STATUS_DONE: set(),
    STATUS_FAILED: set(),
    STATUS_CANCELLED: set(),
    STATUS_TIMED_OUT: set(),
}


def is_terminal(status: RunStatus) -> bool:
    return status in TERMINAL_STATUSES


def is_valid_transition(current_status: RunStatus, next_status: RunStatus) -> bool:
    if current_status == next_status:
        return False
    return next_status in ALLOWED_TRANSITIONS.get(current_status, set())


def assert_valid_transition(current_status: RunStatus, next_status: RunStatus) -> None:
    if not is_valid_transition(current_status, next_status):
        raise ValueError(f"Invalid run state transition: {current_status} -> {next_status}")
