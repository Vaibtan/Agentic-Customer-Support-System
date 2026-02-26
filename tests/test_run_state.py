from __future__ import annotations

import pytest

from src.services.run_state import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STREAMING,
    assert_valid_transition,
    is_terminal,
)


def test_valid_transitions() -> None:
    assert_valid_transition(STATUS_QUEUED, STATUS_RUNNING)
    assert_valid_transition(STATUS_RUNNING, STATUS_STREAMING)
    assert_valid_transition(STATUS_STREAMING, STATUS_DONE)


def test_invalid_terminal_transition_raises() -> None:
    with pytest.raises(ValueError):
        assert_valid_transition(STATUS_DONE, STATUS_RUNNING)


def test_terminal_status_check() -> None:
    assert is_terminal(STATUS_CANCELLED) is True
    assert is_terminal(STATUS_QUEUED) is False
