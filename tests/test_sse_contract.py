from __future__ import annotations

import pytest
from fastapi import HTTPException

from src.api.v1.routes import _parse_last_event_id


def test_parse_last_event_id_accepts_empty() -> None:
    assert _parse_last_event_id(None, "run-1") == 0


def test_parse_last_event_id_mismatch_raises_409() -> None:
    with pytest.raises(HTTPException) as exc:
        _parse_last_event_id("run-2:4", "run-1")
    assert exc.value.status_code == 409


def test_parse_last_event_id_invalid_format_raises_400() -> None:
    with pytest.raises(HTTPException) as exc:
        _parse_last_event_id("invalid", "run-1")
    assert exc.value.status_code == 400
