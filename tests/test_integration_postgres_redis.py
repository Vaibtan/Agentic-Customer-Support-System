from __future__ import annotations

import os
from uuid import uuid4

import pytest
from sqlalchemy import text

from src.core.db import _build_engine
from src.services.job_queue import (
    get_redis_client,
    publish_run_event,
    read_new_events,
    replay_run_events,
)
from src.services.storage import create_conversation, create_or_get_run, get_engine, hash_api_key, initialize_phase1_schema


def _require_integration_env(var_name: str) -> str:
    value = os.getenv(var_name, "").strip()
    if not value:
        pytest.skip(f"{var_name} is not configured")
    return value


@pytest.mark.integration
def test_postgres_idempotency_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    db_url = _require_integration_env("INTEGRATION_DB_STRING")
    monkeypatch.setenv("DB_STRING", db_url)
    _build_engine.cache_clear()

    initialize_phase1_schema()
    tenant_id = f"it_tenant_{uuid4().hex[:10]}"
    api_key = f"it-api-{uuid4().hex[:12]}"
    with get_engine().begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenants (id, name, api_key_hash, config)
                VALUES (:tenant_id, :tenant_name, :api_key_hash, '{}'::jsonb)
                """
            ),
            {
                "tenant_id": tenant_id,
                "tenant_name": "Integration Tenant",
                "api_key_hash": hash_api_key(api_key),
            },
        )

    conversation = create_conversation(tenant_id=tenant_id, metadata={"source": "integration"})
    run_1, created_1 = create_or_get_run(
        conversation_id=conversation["id"],
        tenant_id=tenant_id,
        idempotency_key="integration-idempotency",
    )
    run_2, created_2 = create_or_get_run(
        conversation_id=conversation["id"],
        tenant_id=tenant_id,
        idempotency_key="integration-idempotency",
    )

    assert created_1 is True
    assert created_2 is False
    assert run_1.run_id == run_2.run_id

    with get_engine().begin() as conn:
        conn.execute(text("DELETE FROM tenants WHERE id = :tenant_id"), {"tenant_id": tenant_id})


@pytest.mark.integration
def test_redis_replay_and_stream_semantics(monkeypatch: pytest.MonkeyPatch) -> None:
    redis_url = _require_integration_env("INTEGRATION_REDIS_URL")
    monkeypatch.setenv("REDIS_URL", redis_url)
    get_redis_client.cache_clear()
    redis_client = get_redis_client()

    run_id = f"it-run-{uuid4().hex[:8]}"
    conversation_id = f"it-conv-{uuid4().hex[:8]}"
    seq_key = f"run_seq:{run_id}"
    stream_key = f"run_events:{run_id}"
    try:
        event_1 = publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="tool_call",
            author="database_agent",
            payload={"tool": "run_sql_queries"},
        )
        event_2 = publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="message",
            author="database_agent",
            payload={"text": "partial answer"},
        )

        replayed = replay_run_events(run_id=run_id, after_sequence=1)
        assert [event.sequence for event in replayed] == [2]
        assert replayed[0].event_id == event_2.event_id

        streamed, _ = read_new_events(run_id=run_id, last_stream_id="0-0", block_ms=5)
        assert [event.sequence for event in streamed] == [1, 2]
        assert streamed[0].event_id == event_1.event_id
    finally:
        redis_client.delete(seq_key)
        redis_client.delete(stream_key)

