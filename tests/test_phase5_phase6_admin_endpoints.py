from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from fastapi.testclient import TestClient

from tests.conftest import FakeBackendState


def test_escalations_endpoints(
    integration_client: tuple[TestClient, FakeBackendState],
    monkeypatch,
) -> None:
    client, _ = integration_client
    now = datetime.now(tz=UTC)
    monkeypatch.setattr(
        "src.api.v1.routes.list_escalations",
        lambda **_: [
            {
                "id": "esc-1",
                "conversation_id": "conv-1",
                "run_id": "run-1",
                "reason": "rag_low_confidence",
                "confidence": 0.2,
                "status": "open",
                "details": {"retrieval_rounds": 2},
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    monkeypatch.setattr("src.api.v1.routes.update_escalation_status", lambda **_: True)

    listed = client.get("/v1/escalations?status=open")
    assert listed.status_code == 200
    body = listed.json()
    assert body["escalations"][0]["id"] == "esc-1"

    updated = client.patch("/v1/escalations/esc-1", json={"status": "resolved"})
    assert updated.status_code == 200
    assert updated.json()["updated"] is True


def test_webhook_and_connectors_admin_endpoints(
    integration_client: tuple[TestClient, FakeBackendState],
    monkeypatch,
) -> None:
    client, _ = integration_client
    now = datetime.now(tz=UTC)
    monkeypatch.setattr("src.api.v1.routes.create_webhook_endpoint", lambda **_: "wh-1")
    monkeypatch.setattr(
        "src.api.v1.routes.list_webhook_endpoints",
        lambda **_: [
            {
                "id": "wh-1",
                "endpoint_url": "https://example.com/hook",
                "secret": "shh",
                "is_active": True,
                "created_at": now,
                "updated_at": now,
            }
        ],
    )
    monkeypatch.setattr("src.api.v1.routes.consume_webhook_jobs", lambda **_: 2)
    monkeypatch.setattr(
        "src.api.v1.routes.send_to_zendesk",
        lambda **_: SimpleNamespace(ok=True, status_code=201, response_body="ok", error_message=None),
    )
    monkeypatch.setattr(
        "src.api.v1.routes.send_to_slack",
        lambda **_: SimpleNamespace(ok=True, status_code=200, response_body="ok", error_message=None),
    )

    created = client.post("/v1/admin/webhooks", json={"endpoint_url": "https://example.com/hook", "secret": "shh"})
    assert created.status_code == 200
    assert created.json()["id"] == "wh-1"

    listed = client.get("/v1/admin/webhooks")
    assert listed.status_code == 200
    assert listed.json()["endpoints"][0]["endpoint_url"] == "https://example.com/hook"

    consumed = client.post("/v1/admin/webhooks/consume-once?max_messages=5")
    assert consumed.status_code == 200
    assert consumed.json()["processed"] == 2

    zendesk = client.post(
        "/v1/admin/connectors/zendesk/test",
        json={"subject": "test", "comment": "hello", "external_id": "e-1"},
    )
    assert zendesk.status_code == 200
    assert zendesk.json()["ok"] is True

    slack = client.post("/v1/admin/connectors/slack/test", json={"channel": "#support", "text": "hello"})
    assert slack.status_code == 200
    assert slack.json()["ok"] is True


def test_quota_rbac_audit_export_rls_endpoints(
    integration_client: tuple[TestClient, FakeBackendState],
    monkeypatch,
) -> None:
    client, _ = integration_client
    now = datetime.now(tz=UTC)
    monkeypatch.setattr(
        "src.api.v1.routes.get_tenant_quota",
        lambda tenant_id: {
            "tenant_id": tenant_id,
            "max_conversations_per_day": 100,
            "max_tokens_per_day": 10000,
            "model_tier": "standard",
        },
    )
    monkeypatch.setattr("src.api.v1.routes.set_tenant_quota", lambda **_: None)
    monkeypatch.setattr(
        "src.api.v1.routes.get_tenant_usage",
        lambda **_: {"usage_date": now.date(), "tenant_id": "tenant_test", "conversations_count": 3, "tokens_count": 50},
    )
    monkeypatch.setattr("src.api.v1.routes.set_rbac_role", lambda **_: "rbac-1")
    monkeypatch.setattr(
        "src.api.v1.routes.list_audit_logs",
        lambda **_: [
            {
                "id": "a-1",
                "actor_id": "u-1",
                "actor_role": "admin",
                "action": "quota.update",
                "resource_type": "tenant_quota",
                "resource_id": "tenant_test",
                "payload": {"max_tokens_per_day": 10000},
                "previous_hash": None,
                "entry_hash": "hash-1",
                "created_at": now,
            }
        ],
    )
    monkeypatch.setattr("src.api.v1.routes.purge_expired_conversations", lambda **_: ["conv-1"])
    monkeypatch.setattr(
        "src.api.v1.routes.list_deletion_proofs",
        lambda **_: [
            {
                "id": "d-1",
                "conversation_id": "conv-1",
                "proof_hash": "proof",
                "deleted_at": now,
                "metadata": {"source": "retention_policy"},
            }
        ],
    )
    monkeypatch.setattr(
        "src.api.v1.routes.export_tenant_data",
        lambda **_: {"tenant_id": "tenant_test", "conversations": [{"id": "conv-1"}], "messages": [{"id": "msg-1"}]},
    )
    monkeypatch.setattr(
        "src.api.v1.routes.apply_tenant_rls_policies",
        lambda: SimpleNamespace(tables_applied=["conversations", "messages"]),
    )

    quota = client.get("/v1/admin/quota")
    assert quota.status_code == 200
    assert quota.json()["model_tier"] == "standard"

    updated_quota = client.put(
        "/v1/admin/quota",
        json={"max_conversations_per_day": 200, "max_tokens_per_day": 20000, "model_tier": "premium"},
    )
    assert updated_quota.status_code == 200

    usage = client.get("/v1/admin/usage")
    assert usage.status_code == 200
    assert usage.json()["tokens_count"] == 50

    rbac = client.put("/v1/admin/rbac/roles", json={"subject": "user-2", "role": "agent"})
    assert rbac.status_code == 200
    assert rbac.json()["record_id"] == "rbac-1"

    audit_logs = client.get("/v1/admin/audit-logs?limit=50")
    assert audit_logs.status_code == 200
    assert len(audit_logs.json()["entries"]) == 1

    purged = client.post("/v1/admin/retention/purge")
    assert purged.status_code == 200
    assert purged.json()["deleted_conversation_ids"] == ["conv-1"]

    proofs = client.get("/v1/admin/deletion-proofs")
    assert proofs.status_code == 200
    assert proofs.json()["proofs"][0]["id"] == "d-1"

    exported = client.get("/v1/admin/export")
    assert exported.status_code == 200
    assert exported.json()["tenant_id"] == "tenant_test"

    rls = client.post("/v1/admin/rls/apply")
    assert rls.status_code == 200
    assert rls.json()["tables_applied"] == ["conversations", "messages"]
