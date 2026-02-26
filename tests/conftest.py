from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.api.dependencies import enforce_rate_limit, enforce_tenant_quota, get_actor_context, get_tenant_context
from src.services.authz import ActorContext
from src.services.storage import RunRecord, TenantContext


@dataclass(frozen=True)
class FakeEventEnvelope:
    sse_id: str
    event_id: str
    sequence: int
    conversation_id: str
    run_id: str
    timestamp: str
    author: str
    type: str
    payload: dict[str, Any]


class FakeBackendState:
    def __init__(self, tenant_id: str) -> None:
        self.tenant_id = tenant_id
        self.conversations: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, RunRecord] = {}
        self.run_by_idempotency: dict[tuple[str, str], str] = {}
        self.messages: list[dict[str, Any]] = []
        self.events: dict[str, list[FakeEventEnvelope]] = {}
        self.queue_depth_value = 0
        self.enqueue_calls = 0
        self.quota_allows_create = True

    def create_conversation(self, *, tenant_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        assert tenant_id == self.tenant_id
        conversation_id = str(uuid4())
        created_at = datetime.now(tz=UTC)
        item = {
            "id": conversation_id,
            "tenant_id": tenant_id,
            "session_id": f"session_{conversation_id[:8]}",
            "status": "active",
            "metadata": metadata or {},
            "retention_expires_at": created_at + timedelta(days=90),
            "created_at": created_at,
            "updated_at": created_at,
        }
        self.conversations[conversation_id] = item
        return item

    def get_conversation(self, *, conversation_id: str, tenant_id: str) -> dict[str, Any] | None:
        conversation = self.conversations.get(conversation_id)
        if not conversation or conversation["tenant_id"] != tenant_id:
            return None
        return dict(conversation)

    def list_conversations_with_latest_run(
        self,
        *,
        tenant_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        assert tenant_id == self.tenant_id
        conversation_items = [
            conversation
            for conversation in self.conversations.values()
            if conversation["tenant_id"] == tenant_id
        ]
        conversation_items.sort(key=lambda row: row["updated_at"], reverse=True)

        output: list[dict[str, Any]] = []
        for conversation in conversation_items[offset : offset + limit]:
            runs = [
                run
                for run in self.runs.values()
                if run.conversation_id == conversation["id"] and run.tenant_id == tenant_id
            ]
            runs.sort(key=lambda row: row.created_at, reverse=True)
            latest = runs[0] if runs else None
            output.append(
                {
                    **conversation,
                    "latest_run_id": latest.run_id if latest else None,
                    "latest_run_status": latest.status if latest else None,
                    "latest_run_retry_count": latest.retry_count if latest else None,
                    "latest_run_failure_reason": latest.failure_reason if latest else None,
                    "latest_run_created_at": latest.created_at if latest else None,
                }
            )
        return output

    def create_or_get_run(
        self,
        *,
        conversation_id: str,
        tenant_id: str,
        idempotency_key: str,
    ) -> tuple[RunRecord, bool]:
        key = (conversation_id, idempotency_key)
        existing_run_id = self.run_by_idempotency.get(key)
        if existing_run_id:
            return self.runs[existing_run_id], False

        now = datetime.now(tz=UTC)
        run_id = str(uuid4())
        run = RunRecord(
            run_id=run_id,
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            status="queued",
            idempotency_key=idempotency_key,
            retry_count=0,
            failure_reason=None,
            started_at=None,
            finished_at=None,
            created_at=now,
        )
        self.runs[run_id] = run
        self.run_by_idempotency[key] = run_id
        return run, True

    def get_run(self, *, run_id: str, conversation_id: str | None = None, tenant_id: str | None = None) -> RunRecord | None:
        run = self.runs.get(run_id)
        if not run:
            return None
        if conversation_id and run.conversation_id != conversation_id:
            return None
        if tenant_id and run.tenant_id != tenant_id:
            return None
        return run

    def update_run_status(self, *, run_id: str, next_status: str, failure_reason: str | None = None) -> RunRecord:
        run = self.runs[run_id]
        now = datetime.now(tz=UTC)
        updated = RunRecord(
            run_id=run.run_id,
            conversation_id=run.conversation_id,
            tenant_id=run.tenant_id,
            status=next_status,
            idempotency_key=run.idempotency_key,
            retry_count=run.retry_count,
            failure_reason=failure_reason,
            started_at=run.started_at or (now if next_status in {"running", "streaming"} else None),
            finished_at=now if next_status in {"done", "failed", "cancelled", "timed_out"} else run.finished_at,
            created_at=run.created_at,
        )
        self.runs[run_id] = updated
        return updated

    def insert_message(self, **kwargs: Any) -> str:
        payload = dict(kwargs)
        message_id = str(uuid4())
        payload["id"] = message_id
        payload["created_at"] = datetime.now(tz=UTC)
        self.messages.append(payload)
        return message_id

    def list_messages_for_conversation(self, *, conversation_id: str, tenant_id: str) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for message in self.messages:
            if message["conversation_id"] == conversation_id and message["tenant_id"] == tenant_id:
                output.append(
                    {
                        "id": message["id"],
                        "sender": message["sender"],
                        "content_redacted": message["content_redacted"],
                        "role": message.get("role", {}),
                        "tokens": message.get("tokens", 0),
                        "agent_name": message.get("agent_name"),
                        "tool_calls": message.get("tool_calls", []),
                        "created_at": message["created_at"],
                    }
                )
        output.sort(key=lambda row: row["created_at"])
        return output

    def queue_depth(self) -> int:
        return self.queue_depth_value

    def consume_conversation_quota(self, *, tenant_id: str) -> bool:
        assert tenant_id == self.tenant_id
        return self.quota_allows_create

    def enqueue_run_job(self, *, run_id: str, conversation_id: str, tenant_id: str, user_text: str | None = None) -> str:
        self.enqueue_calls += 1
        return f"{run_id}-job-1"

    def publish_run_event(
        self,
        *,
        run_id: str,
        conversation_id: str,
        event_type: str,
        author: str,
        payload: dict[str, Any],
    ) -> FakeEventEnvelope:
        events = self.events.setdefault(run_id, [])
        sequence = len(events) + 1
        envelope = FakeEventEnvelope(
            sse_id=f"{run_id}:{sequence}",
            event_id=str(uuid4()),
            sequence=sequence,
            conversation_id=conversation_id,
            run_id=run_id,
            timestamp=datetime.now(tz=UTC).isoformat(),
            author=author,
            type=event_type,
            payload=payload,
        )
        events.append(envelope)
        return envelope

    def replay_run_events(self, *, run_id: str, after_sequence: int) -> list[FakeEventEnvelope]:
        return [event for event in self.events.get(run_id, []) if event.sequence > after_sequence]

    def read_new_events(self, *, run_id: str, last_stream_id: str, block_ms: int = 1000) -> tuple[list[FakeEventEnvelope], str]:
        return [], last_stream_id


@pytest.fixture()
def raw_client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    import src.api.app as app_module

    monkeypatch.setattr(app_module, "initialize_phase1_schema", lambda: None)
    monkeypatch.setattr(app_module, "ensure_default_tenant", lambda: None)
    monkeypatch.setattr(app_module, "bootstrap_prompt_registry", lambda: 0)
    app = app_module.create_app()
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def integration_client(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[TestClient, FakeBackendState]:
    import src.api.app as app_module
    import src.api.v1.routes as routes

    monkeypatch.setattr(app_module, "initialize_phase1_schema", lambda: None)
    monkeypatch.setattr(app_module, "ensure_default_tenant", lambda: None)
    monkeypatch.setattr(app_module, "bootstrap_prompt_registry", lambda: 0)

    tenant = TenantContext(
        tenant_id="tenant_test",
        tenant_name="Test Tenant",
        api_key_hash="hash",
        config={"retention_days": 90},
    )
    state = FakeBackendState(tenant_id=tenant.tenant_id)
    actor = ActorContext(tenant_id=tenant.tenant_id, subject="test-admin", role="admin", auth_type="api_key")

    monkeypatch.setattr(routes, "create_conversation", state.create_conversation)
    monkeypatch.setattr(routes, "get_conversation", state.get_conversation)
    monkeypatch.setattr(routes, "list_conversations_with_latest_run", state.list_conversations_with_latest_run)
    monkeypatch.setattr(routes, "create_or_get_run", state.create_or_get_run)
    monkeypatch.setattr(routes, "get_run", state.get_run)
    monkeypatch.setattr(routes, "update_run_status", state.update_run_status)
    monkeypatch.setattr(routes, "insert_message", state.insert_message)
    monkeypatch.setattr(routes, "list_messages_for_conversation", state.list_messages_for_conversation)
    monkeypatch.setattr(routes, "consume_conversation_quota", state.consume_conversation_quota)
    monkeypatch.setattr(routes, "queue_depth", state.queue_depth)
    monkeypatch.setattr(routes, "enqueue_run_job", state.enqueue_run_job)
    monkeypatch.setattr(routes, "publish_run_event", state.publish_run_event)
    monkeypatch.setattr(routes, "replay_run_events", state.replay_run_events)
    monkeypatch.setattr(routes, "read_new_events", state.read_new_events)

    app = app_module.create_app()
    app.dependency_overrides[get_actor_context] = lambda: actor
    app.dependency_overrides[get_tenant_context] = lambda: tenant
    app.dependency_overrides[enforce_rate_limit] = lambda: None
    app.dependency_overrides[enforce_tenant_quota] = lambda: None

    with TestClient(app) as client:
        yield client, state
