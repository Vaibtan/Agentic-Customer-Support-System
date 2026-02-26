from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import pytest

from src.services.adk_session_service import clear_adk_session_service_cache, get_session_service_spike_result
from src.services.run_executor import AgentExecutionResult, execute_run
from src.services.storage import RunRecord


def test_session_service_spike_defaults_to_sqlalchemy_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ADK_SESSION_SERVICE", raising=False)
    clear_adk_session_service_cache()
    result = get_session_service_spike_result()
    assert result.selected_backend in {"sqlalchemy_fallback", "adk_database_session_service"}
    if result.database_session_service_available:
        assert result.selected_backend == "adk_database_session_service"
    else:
        assert result.selected_backend == "sqlalchemy_fallback"


@pytest.mark.asyncio
async def test_execute_run_appends_user_and_assistant_session_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = RunRecord(
        run_id="run-1",
        conversation_id="conv-1",
        tenant_id="tenant-1",
        status="queued",
        idempotency_key="idem-1",
        retry_count=0,
        failure_reason=None,
        started_at=None,
        finished_at=None,
        created_at=datetime.now(tz=UTC),
    )

    statuses: list[str] = []
    published_types: list[str] = []

    @dataclass
    class FakeSession:
        session_id: str

    class FakeSessionService:
        def __init__(self) -> None:
            self.events: list[Any] = []

        async def append_event(self, session: FakeSession, event: Any) -> Any:
            self.events.append(event)
            return event

    fake_session_service = FakeSessionService()

    monkeypatch.setattr("src.services.run_executor.get_run", lambda **_: run)
    monkeypatch.setattr(
        "src.services.run_executor._run_adk_turn",
        lambda **_: AgentExecutionResult(
            agent_name="database_agent",
            tool_calls=[{"name": "run_sql_queries", "args": {"query": "SELECT 1"}}],
            inner_events=[
                {"kind": "transfer", "author": "customer_support_agent", "to_agent": "database_agent"},
                {"kind": "tool", "author": "database_agent", "tool_name": "run_sql_queries", "args": {"query": "SELECT 1"}},
            ],
            assistant_text="42 open tickets",
        ),
    )
    async def fake_get_or_create_session(**_: Any) -> FakeSession:
        return FakeSession("conv-1")

    monkeypatch.setattr("src.services.run_executor.get_or_create_session", fake_get_or_create_session)
    monkeypatch.setattr("src.services.run_executor.get_adk_session_service", lambda: fake_session_service)
    monkeypatch.setattr("src.services.run_executor.insert_message", lambda **_: "msg-1")
    monkeypatch.setattr(
        "src.services.run_executor.publish_run_event",
        lambda **kwargs: published_types.append(kwargs["event_type"]),
    )
    monkeypatch.setattr("src.services.run_executor.send_to_dead_letter", lambda **_: None)

    def fake_update_run_status(*, run_id: str, next_status: str, failure_reason: str | None = None) -> RunRecord:
        statuses.append(next_status)
        return RunRecord(
            run_id=run.run_id,
            conversation_id=run.conversation_id,
            tenant_id=run.tenant_id,
            status=next_status,
            idempotency_key=run.idempotency_key,
            retry_count=run.retry_count,
            failure_reason=failure_reason,
            started_at=run.started_at,
            finished_at=run.finished_at,
            created_at=run.created_at,
        )

    monkeypatch.setattr("src.services.run_executor.update_run_status", fake_update_run_status)

    await execute_run(
        run_id="run-1",
        conversation_id="conv-1",
        tenant_id="tenant-1",
        user_text="How many open tickets are there?",
    )

    assert statuses == ["running", "streaming", "done"]
    assert published_types == ["agent_transfer", "tool_call", "message", "done"]
    assert len(fake_session_service.events) == 2
    assert fake_session_service.events[0].author == "user"
    assert fake_session_service.events[1].author == "database_agent"
