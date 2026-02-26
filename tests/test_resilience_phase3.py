from __future__ import annotations

from typing import Any

import pytest

from src.services.resilience import call_with_resilience_sync


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value

    def delete(self, *keys: str) -> None:
        for key in keys:
            self.data.pop(key, None)

    def incr(self, key: str) -> int:
        value = int(self.data.get(key, "0")) + 1
        self.data[key] = str(value)
        return value

    def expire(self, key: str, seconds: int) -> None:
        return None


def test_resilience_retries_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_redis = FakeRedis()
    monkeypatch.setattr("src.services.resilience.get_redis_client", lambda: fake_redis)
    monkeypatch.setenv("RETRY_ATTEMPTS", "3")
    monkeypatch.setenv("CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5")

    state = {"calls": 0}

    def flaky() -> str:
        state["calls"] += 1
        if state["calls"] < 3:
            raise RuntimeError("transient")
        return "ok"

    result = call_with_resilience_sync(
        service_name="test",
        operation_name="flaky",
        fn=flaky,
    )
    assert result == "ok"
    assert state["calls"] == 3
