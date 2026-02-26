from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import Header, HTTPException, status
from fastapi.testclient import TestClient

from src.api.dependencies import enforce_rate_limit, enforce_tenant_quota, get_actor_context, get_tenant_context
from src.services.authz import ActorContext
from src.services.storage import RunRecord, TenantContext


class MultiTenantBackendState:
    def __init__(self) -> None:
        self.conversations: dict[str, dict[str, Any]] = {}
        self.runs: dict[str, RunRecord] = {}
        self.run_by_idempotency: dict[tuple[str, str], str] = {}
        self.messages: list[dict[str, Any]] = []
        self.events: dict[str, list[dict[str, Any]]] = {}

    def create_conversation(self, *, tenant_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        conversation_id = f"conv-{len(self.conversations) + 1}"
        now = datetime.now(tz=UTC)
        row = {
            "id": conversation_id,
            "tenant_id": tenant_id,
            "session_id": f"session-{conversation_id}",
            "status": "active",
            "metadata": metadata or {},
            "retention_expires_at": now,
            "created_at": now,
            "updated_at": now,
        }
        self.conversations[conversation_id] = row
        return row

    def get_conversation(self, *, conversation_id: str, tenant_id: str) -> dict[str, Any] | None:
        row = self.conversations.get(conversation_id)
        if not row or row["tenant_id"] != tenant_id:
            return None
        return dict(row)

    def list_conversations_with_latest_run(
        self,
        *,
        tenant_id: str,
        limit: int = 20,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        rows = [item for item in self.conversations.values() if item["tenant_id"] == tenant_id]
        rows.sort(key=lambda item: item["updated_at"], reverse=True)
        output: list[dict[str, Any]] = []
        for row in rows[offset : offset + limit]:
            runs = [run for run in self.runs.values() if run.conversation_id == row["id"] and run.tenant_id == tenant_id]
            runs.sort(key=lambda run: run.created_at, reverse=True)
            latest = runs[0] if runs else None
            output.append(
                {
                    **row,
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
        existing = self.run_by_idempotency.get(key)
        if existing:
            return self.runs[existing], False

        run_id = f"run-{len(self.runs) + 1}"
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
            created_at=datetime.now(tz=UTC),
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
        updated = RunRecord(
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
        self.runs[run_id] = updated
        return updated

    def insert_message(self, **kwargs: Any) -> str:
        message_id = f"msg-{len(self.messages) + 1}"
        self.messages.append({"id": message_id, **kwargs, "created_at": datetime.now(tz=UTC)})
        return message_id

    def list_messages_for_conversation(self, *, conversation_id: str, tenant_id: str) -> list[dict[str, Any]]:
        return [
            {
                "id": row["id"],
                "sender": row["sender"],
                "content_redacted": row["content_redacted"],
                "role": row.get("role", {}),
                "tokens": row.get("tokens", 0),
                "agent_name": row.get("agent_name"),
                "tool_calls": row.get("tool_calls", []),
                "created_at": row["created_at"],
            }
            for row in self.messages
            if row["conversation_id"] == conversation_id and row["tenant_id"] == tenant_id
        ]

    def queue_depth(self) -> int:
        return 0

    def consume_conversation_quota(self, *, tenant_id: str) -> bool:
        return True

    def enqueue_run_job(self, **_: Any) -> str:
        return "job-1"

    def publish_run_event(self, *, run_id: str, conversation_id: str, event_type: str, author: str, payload: dict[str, Any]) -> Any:
        sequence = len(self.events.setdefault(run_id, [])) + 1
        envelope = {
            "sse_id": f"{run_id}:{sequence}",
            "event_id": f"event-{sequence}",
            "sequence": sequence,
            "conversation_id": conversation_id,
            "run_id": run_id,
            "timestamp": datetime.now(tz=UTC).isoformat(),
            "author": author,
            "type": event_type,
            "payload": payload,
        }
        self.events[run_id].append(envelope)
        return type("Envelope", (), envelope)

    def replay_run_events(self, *, run_id: str, after_sequence: int) -> list[Any]:
        output = []
        for row in self.events.get(run_id, []):
            if row["sequence"] > after_sequence:
                output.append(type("Envelope", (), row))
        return output

    def read_new_events(self, *, run_id: str, last_stream_id: str, block_ms: int = 1000) -> tuple[list[Any], str]:
        return [], last_stream_id


@pytest.fixture()
def tenant_scoped_client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, MultiTenantBackendState]:
    import src.api.app as app_module
    import src.api.v1.routes as routes

    monkeypatch.setattr(app_module, "initialize_phase1_schema", lambda: None)
    monkeypatch.setattr(app_module, "ensure_default_tenant", lambda: None)
    monkeypatch.setattr(app_module, "bootstrap_prompt_registry", lambda: 0)

    state = MultiTenantBackendState()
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

    tenant_map = {
        "tenant-a-key": TenantContext(tenant_id="tenant-a", tenant_name="Tenant A", api_key_hash="h1", config={}),
        "tenant-b-key": TenantContext(tenant_id="tenant-b", tenant_name="Tenant B", api_key_hash="h2", config={}),
    }

    def tenant_override(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> TenantContext:
        if not x_api_key or x_api_key not in tenant_map:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
        return tenant_map[x_api_key]

    def actor_override(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> ActorContext:
        if not x_api_key or x_api_key not in tenant_map:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key")
        tenant = tenant_map[x_api_key]
        return ActorContext(tenant_id=tenant.tenant_id, subject=f"user-{tenant.tenant_id}", role="admin", auth_type="api_key")

    app = app_module.create_app()
    app.dependency_overrides[get_actor_context] = actor_override
    app.dependency_overrides[get_tenant_context] = tenant_override
    app.dependency_overrides[enforce_rate_limit] = lambda: None
    app.dependency_overrides[enforce_tenant_quota] = lambda: None

    with TestClient(app) as client:
        yield client, state


def test_tenant_scope_prevents_cross_tenant_transcript_and_cancel(
    tenant_scoped_client: tuple[TestClient, MultiTenantBackendState],
) -> None:
    client, state = tenant_scoped_client

    conv_a = client.post("/v1/conversations", headers={"X-API-Key": "tenant-a-key"}, json={"metadata": {}})
    conv_b = client.post("/v1/conversations", headers={"X-API-Key": "tenant-b-key"}, json={"metadata": {}})
    assert conv_a.status_code == 200
    assert conv_b.status_code == 200
    conversation_a = conv_a.json()["id"]

    run_a, _ = state.create_or_get_run(
        conversation_id=conversation_a,
        tenant_id="tenant-a",
        idempotency_key="idem-a",
    )

    list_b = client.get("/v1/conversations", headers={"X-API-Key": "tenant-b-key"})
    assert list_b.status_code == 200
    assert all(item["tenant_id"] == "tenant-b" for item in list_b.json()["conversations"])

    transcript_b = client.get(
        f"/v1/conversations/{conversation_a}/transcript",
        headers={"X-API-Key": "tenant-b-key"},
    )
    assert transcript_b.status_code == 404

    cancel_b = client.delete(
        f"/v1/conversations/{conversation_a}/runs/{run_a.run_id}",
        headers={"X-API-Key": "tenant-b-key"},
    )
    assert cancel_b.status_code == 404

    events_b = client.get(
        f"/v1/conversations/{conversation_a}/runs/{run_a.run_id}/events",
        headers={"X-API-Key": "tenant-b-key"},
    )
    assert events_b.status_code == 404
