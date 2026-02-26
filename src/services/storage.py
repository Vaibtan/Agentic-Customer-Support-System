from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

from contextlib import contextmanager
from typing import Generator

from sqlalchemy import text
from sqlalchemy.engine import Connection, RowMapping

from src.core.db import get_engine
from src.core.crypto import decrypt_text, encrypt_text
from src.services.run_state import (
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    STATUS_STREAMING,
    STATUS_TIMED_OUT,
    assert_valid_transition,
    is_terminal,
)


@contextmanager
def _tenant_txn(tenant_id: str) -> Generator[Connection, None, None]:
    """Open a transaction with ``app.tenant_id`` set for RLS enforcement.

    Every storage function that touches a tenant-scoped table should use
    this instead of bare ``get_engine().begin()``.
    """
    with get_engine().begin() as conn:
        conn.execute(text("SET LOCAL app.tenant_id = :tid"), {"tid": tenant_id})
        yield conn


@contextmanager
def _tenant_ro(tenant_id: str) -> Generator[Connection, None, None]:
    """Open a read-only connection with ``app.tenant_id`` set for RLS."""
    with get_engine().begin() as conn:
        conn.execute(text("SET LOCAL app.tenant_id = :tid"), {"tid": tenant_id})
        yield conn


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    tenant_name: str
    api_key_hash: str
    config: dict[str, Any]


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    conversation_id: str
    tenant_id: str
    status: str
    idempotency_key: str
    retry_count: int
    failure_reason: str | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def hash_api_key(raw_api_key: str) -> str:
    return hashlib.sha256(raw_api_key.encode("utf-8")).hexdigest()


def initialize_phase1_schema() -> None:
    engine = get_engine()
    create_statements = [
        """
        CREATE TABLE IF NOT EXISTS tenants (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            api_key_hash TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            config JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            session_id TEXT,
            status TEXT NOT NULL DEFAULT 'active',
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            retention_expires_at TIMESTAMPTZ NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            sender TEXT NOT NULL,
            content_redacted TEXT NOT NULL,
            content_encrypted TEXT NOT NULL,
            encryption_key_id TEXT NOT NULL,
            role JSONB NOT NULL DEFAULT '{}'::jsonb,
            tokens INTEGER NOT NULL DEFAULT 0,
            agent_name TEXT,
            tool_calls JSONB NOT NULL DEFAULT '[]'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            idempotency_key TEXT NOT NULL,
            status TEXT NOT NULL,
            retry_count INTEGER NOT NULL DEFAULT 0,
            failure_reason TEXT,
            started_at TIMESTAMPTZ,
            finished_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE(conversation_id, idempotency_key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS deletion_log (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversation_id TEXT,
            policy TEXT NOT NULL,
            deleted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS adk_sessions (
            app_name TEXT NOT NULL,
            user_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            state JSONB NOT NULL DEFAULT '{}'::jsonb,
            events JSONB NOT NULL DEFAULT '[]'::jsonb,
            last_update_time DOUBLE PRECISION NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (app_name, user_id, session_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS adk_app_state (
            app_name TEXT NOT NULL,
            key TEXT NOT NULL,
            value JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (app_name, key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS adk_user_state (
            app_name TEXT NOT NULL,
            user_id TEXT NOT NULL,
            key TEXT NOT NULL,
            value JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (app_name, user_id, key)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS prompt_versions (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            agent_name TEXT NOT NULL,
            version INTEGER NOT NULL,
            model TEXT NOT NULL,
            prompt_text TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT FALSE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (tenant_id, agent_name, version)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS tenant_quotas (
            tenant_id TEXT PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
            max_conversations_per_day INTEGER NOT NULL DEFAULT 1000,
            max_tokens_per_day INTEGER NOT NULL DEFAULT 1000000,
            model_tier TEXT NOT NULL DEFAULT 'standard',
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS tenant_usage_daily (
            usage_date DATE NOT NULL,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversations_count INTEGER NOT NULL DEFAULT 0,
            tokens_count INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (usage_date, tenant_id)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS audit_logs (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            actor_id TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            action TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            resource_id TEXT,
            payload JSONB NOT NULL DEFAULT '{}'::jsonb,
            previous_hash TEXT,
            entry_hash TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS escalations (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
            reason TEXT NOT NULL,
            confidence DOUBLE PRECISION,
            status TEXT NOT NULL DEFAULT 'open',
            details JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS webhook_endpoints (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            endpoint_url TEXT NOT NULL,
            secret TEXT NOT NULL,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS webhook_delivery_attempts (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            endpoint_id TEXT NOT NULL REFERENCES webhook_endpoints(id) ON DELETE CASCADE,
            run_id TEXT NOT NULL,
            event_id TEXT,
            attempt INTEGER NOT NULL,
            status_code INTEGER,
            success BOOLEAN NOT NULL DEFAULT FALSE,
            error_message TEXT,
            response_body TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS deletion_proofs (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversation_id TEXT,
            proof_hash TEXT NOT NULL,
            deleted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS rbac_users (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            subject TEXT NOT NULL,
            role TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (tenant_id, subject)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS rag_evaluations (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversation_id TEXT,
            run_id TEXT,
            precision_at_k DOUBLE PRECISION,
            recall_at_k DOUBLE PRECISION,
            mrr DOUBLE PRECISION,
            faithfulness DOUBLE PRECISION,
            relevance DOUBLE PRECISION,
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_conversations_tenant ON conversations(tenant_id)",
        "CREATE INDEX IF NOT EXISTS idx_messages_conversation_created ON messages(conversation_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_conversation_created ON runs(conversation_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_adk_sessions_user ON adk_sessions(app_name, user_id, last_update_time DESC)",
        "CREATE INDEX IF NOT EXISTS idx_prompt_versions_active ON prompt_versions(tenant_id, agent_name, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_escalations_status ON escalations(tenant_id, status, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_webhook_endpoints_active ON webhook_endpoints(tenant_id, is_active)",
        "CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant_time ON audit_logs(tenant_id, created_at DESC)",
    ]

    with engine.begin() as conn:
        for statement in create_statements:
            conn.execute(text(statement))


def ensure_default_tenant() -> None:
    default_api_key = os.getenv("DEFAULT_TENANT_API_KEY", "dev-api-key")
    default_tenant_id = os.getenv("DEFAULT_TENANT_ID", "tenant_default")
    default_tenant_name = os.getenv("DEFAULT_TENANT_NAME", "Default Tenant")
    default_config = {
        "retention_days": int(os.getenv("DEFAULT_TENANT_RETENTION_DAYS", "90")),
    }

    with get_engine().begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenants (id, name, api_key_hash, config)
                VALUES (:tenant_id, :tenant_name, :api_key_hash, CAST(:config AS JSONB))
                ON CONFLICT (id) DO NOTHING
                """
            ),
            {
                "tenant_id": default_tenant_id,
                "tenant_name": default_tenant_name,
                "api_key_hash": hash_api_key(default_api_key),
                "config": json.dumps(default_config),
            },
        )
        conn.execute(
            text(
                """
                INSERT INTO rbac_users (id, tenant_id, subject, role)
                VALUES (:id, :tenant_id, :subject, 'admin')
                ON CONFLICT (tenant_id, subject) DO NOTHING
                """
            ),
            {
                "id": str(uuid4()),
                "tenant_id": default_tenant_id,
                "subject": default_tenant_id,
            },
        )


def resolve_tenant_by_api_key(raw_api_key: str) -> TenantContext | None:
    api_key_hash = hash_api_key(raw_api_key)
    with get_engine().connect() as conn:
        result = conn.execute(
            text(
                """
                SELECT id, name, api_key_hash, config
                FROM tenants
                WHERE api_key_hash = :api_key_hash
                LIMIT 1
                """
            ),
            {"api_key_hash": api_key_hash},
        ).mappings().first()
    if not result:
        return None
    config = result["config"] if isinstance(result["config"], dict) else {}
    return TenantContext(
        tenant_id=result["id"],
        tenant_name=result["name"],
        api_key_hash=result["api_key_hash"],
        config=config,
    )


def resolve_tenant_by_id(tenant_id: str) -> TenantContext | None:
    with get_engine().connect() as conn:
        result = conn.execute(
            text(
                """
                SELECT id, name, api_key_hash, config
                FROM tenants
                WHERE id = :tenant_id
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().first()
    if not result:
        return None
    config = result["config"] if isinstance(result["config"], dict) else {}
    return TenantContext(
        tenant_id=result["id"],
        tenant_name=result["name"],
        api_key_hash=result["api_key_hash"],
        config=config,
    )


def create_conversation(*, tenant_id: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    conversation_id = str(uuid4())
    session_id = f"session_{conversation_id[:8]}"
    now = _utcnow()
    retention_days = get_tenant_retention_days(tenant_id)
    retention_expires_at = now + timedelta(days=retention_days)

    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO conversations (id, tenant_id, session_id, status, metadata, retention_expires_at, created_at, updated_at)
                VALUES (:id, :tenant_id, :session_id, 'active', CAST(:metadata AS JSONB), :retention_expires_at, :created_at, :updated_at)
                """
            ),
            {
                "id": conversation_id,
                "tenant_id": tenant_id,
                "session_id": session_id,
                "metadata": json.dumps(metadata or {}),
                "retention_expires_at": retention_expires_at,
                "created_at": now,
                "updated_at": now,
            },
        )

    return {
        "id": conversation_id,
        "tenant_id": tenant_id,
        "session_id": session_id,
        "retention_expires_at": retention_expires_at,
        "created_at": now,
    }


def get_conversation(*, conversation_id: str, tenant_id: str) -> dict[str, Any] | None:
    with _tenant_ro(tenant_id) as conn:
        row = conn.execute(
            text(
                """
                SELECT id, tenant_id, session_id, status, metadata, retention_expires_at, created_at, updated_at
                FROM conversations
                WHERE id = :conversation_id AND tenant_id = :tenant_id
                """
            ),
            {"conversation_id": conversation_id, "tenant_id": tenant_id},
        ).mappings().first()
    return dict(row) if row else None


def list_conversations_with_latest_run(*, tenant_id: str, limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                """
                SELECT
                    c.id,
                    c.tenant_id,
                    c.session_id,
                    c.status,
                    c.metadata,
                    c.retention_expires_at,
                    c.created_at,
                    c.updated_at,
                    r.id AS latest_run_id,
                    r.status AS latest_run_status,
                    r.retry_count AS latest_run_retry_count,
                    r.failure_reason AS latest_run_failure_reason,
                    r.created_at AS latest_run_created_at
                FROM conversations c
                LEFT JOIN LATERAL (
                    SELECT id, status, retry_count, failure_reason, created_at
                    FROM runs
                    WHERE conversation_id = c.id AND tenant_id = :tenant_id
                    ORDER BY created_at DESC
                    LIMIT 1
                ) r ON TRUE
                WHERE c.tenant_id = :tenant_id
                ORDER BY c.updated_at DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            {"tenant_id": tenant_id, "limit": limit, "offset": offset},
        ).mappings().all()
    return [dict(row) for row in rows]


def insert_message(
    *,
    conversation_id: str,
    tenant_id: str,
    sender: str,
    content_redacted: str,
    content_encrypted: str,
    encryption_key_id: str,
    role: dict[str, Any] | None = None,
    tokens: int = 0,
    agent_name: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> str:
    message_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO messages (
                    id, conversation_id, tenant_id, sender, content_redacted, content_encrypted, encryption_key_id,
                    role, tokens, agent_name, tool_calls
                )
                VALUES (
                    :id, :conversation_id, :tenant_id, :sender, :content_redacted, :content_encrypted, :encryption_key_id,
                    CAST(:role AS JSONB), :tokens, :agent_name, CAST(:tool_calls AS JSONB)
                )
                """
            ),
            {
                "id": message_id,
                "conversation_id": conversation_id,
                "tenant_id": tenant_id,
                "sender": sender,
                "content_redacted": content_redacted,
                "content_encrypted": content_encrypted,
                "encryption_key_id": encryption_key_id,
                "role": json.dumps(role or {}),
                "tokens": tokens,
                "agent_name": agent_name,
                "tool_calls": json.dumps(tool_calls or []),
            },
        )
    return message_id


def create_or_get_run(
    *,
    conversation_id: str,
    tenant_id: str,
    idempotency_key: str,
) -> tuple[RunRecord, bool]:
    with _tenant_txn(tenant_id) as conn:
        existing = conn.execute(
            text(
                """
                SELECT id, conversation_id, tenant_id, idempotency_key, status, retry_count, failure_reason, started_at, finished_at, created_at
                FROM runs
                WHERE conversation_id = :conversation_id AND idempotency_key = :idempotency_key
                LIMIT 1
                """
            ),
            {"conversation_id": conversation_id, "idempotency_key": idempotency_key},
        ).mappings().first()

        if existing:
            return _to_run_record(existing), False

        run_id = str(uuid4())
        now = _utcnow()
        conn.execute(
            text(
                """
                INSERT INTO runs (id, conversation_id, tenant_id, idempotency_key, status, retry_count, created_at)
                VALUES (:id, :conversation_id, :tenant_id, :idempotency_key, :status, 0, :created_at)
                """
            ),
            {
                "id": run_id,
                "conversation_id": conversation_id,
                "tenant_id": tenant_id,
                "idempotency_key": idempotency_key,
                "status": STATUS_QUEUED,
                "created_at": now,
            },
        )

    return (
        RunRecord(
            run_id=run_id,
            conversation_id=conversation_id,
            tenant_id=tenant_id,
            status=STATUS_QUEUED,
            idempotency_key=idempotency_key,
            retry_count=0,
            failure_reason=None,
            started_at=None,
            finished_at=None,
            created_at=now,
        ),
        True,
    )


def get_run(*, run_id: str, conversation_id: str | None = None, tenant_id: str | None = None) -> RunRecord | None:
    clauses = ["id = :run_id"]
    params: dict[str, Any] = {"run_id": run_id}
    if conversation_id:
        clauses.append("conversation_id = :conversation_id")
        params["conversation_id"] = conversation_id
    if tenant_id:
        clauses.append("tenant_id = :tenant_id")
        params["tenant_id"] = tenant_id

    where_clause = " AND ".join(clauses)
    with get_engine().connect() as conn:
        row = conn.execute(
            text(
                f"""
                SELECT id, conversation_id, tenant_id, idempotency_key, status, retry_count, failure_reason, started_at, finished_at, created_at
                FROM runs
                WHERE {where_clause}
                LIMIT 1
                """
            ),
            params,
        ).mappings().first()
    return _to_run_record(row) if row else None


def list_stale_queued_runs(*, older_than_seconds: int = 30, limit: int = 100) -> list[RunRecord]:
    with get_engine().connect() as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, conversation_id, tenant_id, idempotency_key, status, retry_count, failure_reason, started_at, finished_at, created_at
                FROM runs
                WHERE status = :status
                  AND created_at <= NOW() - make_interval(secs => :older_than_seconds)
                ORDER BY created_at ASC
                LIMIT :limit
                """
            ),
            {
                "status": STATUS_QUEUED,
                "older_than_seconds": older_than_seconds,
                "limit": limit,
            },
        ).mappings().all()
    return [_to_run_record(row) for row in rows]


def get_latest_user_message(*, conversation_id: str, tenant_id: str) -> str | None:
    with _tenant_ro(tenant_id) as conn:
        row = conn.execute(
            text(
                """
                SELECT content_redacted
                FROM messages
                WHERE conversation_id = :conversation_id
                  AND tenant_id = :tenant_id
                  AND sender = 'user'
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {
                "conversation_id": conversation_id,
                "tenant_id": tenant_id,
            },
        ).mappings().first()
    if not row:
        return None
    value = row.get("content_redacted")
    return str(value) if value is not None else None


def update_run_status(*, run_id: str, next_status: str, failure_reason: str | None = None) -> RunRecord:
    with get_engine().begin() as conn:
        row = conn.execute(
            text(
                """
                SELECT id, conversation_id, tenant_id, idempotency_key, status, retry_count, failure_reason, started_at, finished_at, created_at
                FROM runs
                WHERE id = :run_id
                LIMIT 1
                """
            ),
            {"run_id": run_id},
        ).mappings().first()
        if not row:
            raise ValueError(f"Run not found: {run_id}")

        current = _to_run_record(row)
        assert_valid_transition(current.status, next_status)

        now = _utcnow()
        started_at = current.started_at
        finished_at = current.finished_at
        if next_status in {STATUS_RUNNING, STATUS_STREAMING} and started_at is None:
            started_at = now
        if is_terminal(next_status):
            finished_at = now

        conn.execute(
            text(
                """
                UPDATE runs
                SET status = :status,
                    failure_reason = :failure_reason,
                    started_at = :started_at,
                    finished_at = :finished_at
                WHERE id = :run_id
                """
            ),
            {
                "run_id": run_id,
                "status": next_status,
                "failure_reason": failure_reason,
                "started_at": started_at,
                "finished_at": finished_at,
            },
        )

    updated = get_run(run_id=run_id)
    if not updated:
        raise ValueError(f"Run not found after update: {run_id}")
    return updated


def increment_run_retry_count(*, run_id: str) -> None:
    with get_engine().begin() as conn:
        conn.execute(
            text("UPDATE runs SET retry_count = retry_count + 1 WHERE id = :run_id"),
            {"run_id": run_id},
        )


def list_messages_for_conversation(*, conversation_id: str, tenant_id: str) -> list[dict[str, Any]]:
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, sender, content_redacted, role, tokens, agent_name, tool_calls, created_at
                FROM messages
                WHERE conversation_id = :conversation_id AND tenant_id = :tenant_id
                ORDER BY created_at ASC
                """
            ),
            {"conversation_id": conversation_id, "tenant_id": tenant_id},
        ).mappings().all()
    return [dict(row) for row in rows]


def get_tenant_retention_days(tenant_id: str) -> int:
    with get_engine().connect() as conn:
        row = conn.execute(
            text("SELECT config FROM tenants WHERE id = :tenant_id"),
            {"tenant_id": tenant_id},
        ).mappings().first()
    if not row or not isinstance(row["config"], dict):
        return 90
    retention = row["config"].get("retention_days", 90)
    try:
        return max(1, int(retention))
    except (TypeError, ValueError):
        return 90


def _to_run_record(row: RowMapping[str, Any]) -> RunRecord:
    return RunRecord(
        run_id=row["id"],
        conversation_id=row["conversation_id"],
        tenant_id=row["tenant_id"],
        status=row["status"],
        idempotency_key=row["idempotency_key"],
        retry_count=row["retry_count"],
        failure_reason=row["failure_reason"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        created_at=row["created_at"],
    )


def upsert_prompt_version(
    *,
    tenant_id: str,
    agent_name: str,
    version: int,
    model: str,
    prompt_text: str,
    is_active: bool = False,
) -> str:
    prompt_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO prompt_versions (id, tenant_id, agent_name, version, model, prompt_text, is_active)
                VALUES (:id, :tenant_id, :agent_name, :version, :model, :prompt_text, :is_active)
                ON CONFLICT (tenant_id, agent_name, version)
                DO UPDATE SET
                    model = EXCLUDED.model,
                    prompt_text = EXCLUDED.prompt_text,
                    is_active = EXCLUDED.is_active,
                    updated_at = NOW()
                """
            ),
            {
                "id": prompt_id,
                "tenant_id": tenant_id,
                "agent_name": agent_name,
                "version": version,
                "model": model,
                "prompt_text": prompt_text,
                "is_active": is_active,
            },
        )
        if is_active:
            conn.execute(
                text(
                    """
                    UPDATE prompt_versions
                    SET is_active = FALSE, updated_at = NOW()
                    WHERE tenant_id = :tenant_id
                      AND agent_name = :agent_name
                      AND version <> :version
                    """
                ),
                {
                    "tenant_id": tenant_id,
                    "agent_name": agent_name,
                    "version": version,
                },
            )
    return prompt_id


def get_active_prompt_version(*, tenant_id: str, agent_name: str) -> dict[str, Any] | None:
    with _tenant_ro(tenant_id) as conn:
        row = conn.execute(
            text(
                """
                SELECT id, tenant_id, agent_name, version, model, prompt_text, is_active, created_at, updated_at
                FROM prompt_versions
                WHERE tenant_id = :tenant_id
                  AND agent_name = :agent_name
                  AND is_active = TRUE
                ORDER BY version DESC
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id, "agent_name": agent_name},
        ).mappings().first()
    return dict(row) if row else None


def get_tenant_quota(tenant_id: str) -> dict[str, Any]:
    with _tenant_txn(tenant_id) as conn:
        row = conn.execute(
            text(
                """
                SELECT tenant_id, max_conversations_per_day, max_tokens_per_day, model_tier
                FROM tenant_quotas
                WHERE tenant_id = :tenant_id
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().first()
        if row:
            return dict(row)

        conn.execute(
            text(
                """
                INSERT INTO tenant_quotas (tenant_id)
                VALUES (:tenant_id)
                ON CONFLICT (tenant_id) DO NOTHING
                """
            ),
            {"tenant_id": tenant_id},
        )
        created = conn.execute(
            text(
                """
                SELECT tenant_id, max_conversations_per_day, max_tokens_per_day, model_tier
                FROM tenant_quotas
                WHERE tenant_id = :tenant_id
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().first()
    return dict(created) if created else {
        "tenant_id": tenant_id,
        "max_conversations_per_day": 1000,
        "max_tokens_per_day": 1000000,
        "model_tier": "standard",
    }


def set_tenant_quota(
    *,
    tenant_id: str,
    max_conversations_per_day: int,
    max_tokens_per_day: int,
    model_tier: str,
) -> None:
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenant_quotas (tenant_id, max_conversations_per_day, max_tokens_per_day, model_tier)
                VALUES (:tenant_id, :max_conversations_per_day, :max_tokens_per_day, :model_tier)
                ON CONFLICT (tenant_id)
                DO UPDATE SET
                    max_conversations_per_day = EXCLUDED.max_conversations_per_day,
                    max_tokens_per_day = EXCLUDED.max_tokens_per_day,
                    model_tier = EXCLUDED.model_tier,
                    updated_at = NOW()
                """
            ),
            {
                "tenant_id": tenant_id,
                "max_conversations_per_day": max_conversations_per_day,
                "max_tokens_per_day": max_tokens_per_day,
                "model_tier": model_tier,
            },
        )


def increment_tenant_usage(
    *,
    tenant_id: str,
    conversations_delta: int = 0,
    tokens_delta: int = 0,
    usage_day: date | None = None,
) -> dict[str, Any]:
    target_day = usage_day or _utcnow().date()
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenant_usage_daily (usage_date, tenant_id, conversations_count, tokens_count)
                VALUES (:usage_date, :tenant_id, 0, 0)
                ON CONFLICT (usage_date, tenant_id) DO NOTHING
                """
            ),
            {"usage_date": target_day, "tenant_id": tenant_id},
        )
        conn.execute(
            text(
                """
                UPDATE tenant_usage_daily
                SET conversations_count = conversations_count + :conversations_delta,
                    tokens_count = tokens_count + :tokens_delta,
                    updated_at = NOW()
                WHERE usage_date = :usage_date
                  AND tenant_id = :tenant_id
                """
            ),
            {
                "usage_date": target_day,
                "tenant_id": tenant_id,
                "conversations_delta": conversations_delta,
                "tokens_delta": tokens_delta,
            },
        )
        row = conn.execute(
            text(
                """
                SELECT usage_date, tenant_id, conversations_count, tokens_count
                FROM tenant_usage_daily
                WHERE usage_date = :usage_date
                  AND tenant_id = :tenant_id
                LIMIT 1
                """
            ),
            {"usage_date": target_day, "tenant_id": tenant_id},
        ).mappings().first()
    return dict(row) if row else {
        "usage_date": target_day,
        "tenant_id": tenant_id,
        "conversations_count": 0,
        "tokens_count": 0,
    }


def consume_conversation_quota(*, tenant_id: str, usage_day: date | None = None) -> bool:
    target_day = usage_day or _utcnow().date()
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO tenant_quotas (tenant_id)
                VALUES (:tenant_id)
                ON CONFLICT (tenant_id) DO NOTHING
                """
            ),
            {"tenant_id": tenant_id},
        )
        conn.execute(
            text(
                """
                INSERT INTO tenant_usage_daily (usage_date, tenant_id, conversations_count, tokens_count)
                VALUES (:usage_date, :tenant_id, 0, 0)
                ON CONFLICT (usage_date, tenant_id) DO NOTHING
                """
            ),
            {"usage_date": target_day, "tenant_id": tenant_id},
        )
        result = conn.execute(
            text(
                """
                UPDATE tenant_usage_daily AS u
                SET conversations_count = conversations_count + 1,
                    updated_at = NOW()
                WHERE u.usage_date = :usage_date
                  AND u.tenant_id = :tenant_id
                  AND u.conversations_count < (
                      SELECT q.max_conversations_per_day
                      FROM tenant_quotas AS q
                      WHERE q.tenant_id = :tenant_id
                  )
                """
            ),
            {"usage_date": target_day, "tenant_id": tenant_id},
        )
    return result.rowcount > 0


def get_tenant_usage(*, tenant_id: str, usage_day: date | None = None) -> dict[str, Any]:
    target_day = usage_day or _utcnow().date()
    with _tenant_ro(tenant_id) as conn:
        row = conn.execute(
            text(
                """
                SELECT usage_date, tenant_id, conversations_count, tokens_count
                FROM tenant_usage_daily
                WHERE usage_date = :usage_date
                  AND tenant_id = :tenant_id
                LIMIT 1
                """
            ),
            {"usage_date": target_day, "tenant_id": tenant_id},
        ).mappings().first()
    if not row:
        return {
            "usage_date": target_day,
            "tenant_id": tenant_id,
            "conversations_count": 0,
            "tokens_count": 0,
        }
    return dict(row)


def append_audit_log(
    *,
    tenant_id: str,
    actor_id: str,
    actor_role: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> str:
    payload_json = json.dumps(payload or {}, sort_keys=True)
    entry_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        previous = conn.execute(
            text(
                """
                SELECT entry_hash
                FROM audit_logs
                WHERE tenant_id = :tenant_id
                ORDER BY created_at DESC
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().first()
        previous_hash = str(previous["entry_hash"]) if previous else ""
        digest = hashlib.sha256(
            f"{tenant_id}|{actor_id}|{actor_role}|{action}|{resource_type}|{resource_id or ''}|{payload_json}|{previous_hash}".encode(
                "utf-8"
            )
        ).hexdigest()
        conn.execute(
            text(
                """
                INSERT INTO audit_logs (
                    id, tenant_id, actor_id, actor_role, action, resource_type, resource_id,
                    payload, previous_hash, entry_hash
                )
                VALUES (
                    :id, :tenant_id, :actor_id, :actor_role, :action, :resource_type, :resource_id,
                    CAST(:payload AS JSONB), :previous_hash, :entry_hash
                )
                """
            ),
            {
                "id": entry_id,
                "tenant_id": tenant_id,
                "actor_id": actor_id,
                "actor_role": actor_role,
                "action": action,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "payload": payload_json,
                "previous_hash": previous_hash or None,
                "entry_hash": digest,
            },
        )
    return entry_id


def list_audit_logs(*, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, actor_id, actor_role, action, resource_type, resource_id, payload, previous_hash, entry_hash, created_at
                FROM audit_logs
                WHERE tenant_id = :tenant_id
                ORDER BY created_at DESC
                LIMIT :limit
                """
            ),
            {"tenant_id": tenant_id, "limit": limit},
        ).mappings().all()
    return [dict(row) for row in rows]


def create_escalation(
    *,
    tenant_id: str,
    conversation_id: str,
    run_id: str,
    reason: str,
    confidence: float | None = None,
    details: dict[str, Any] | None = None,
) -> str:
    escalation_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO escalations (id, tenant_id, conversation_id, run_id, reason, confidence, status, details)
                VALUES (:id, :tenant_id, :conversation_id, :run_id, :reason, :confidence, 'open', CAST(:details AS JSONB))
                """
            ),
            {
                "id": escalation_id,
                "tenant_id": tenant_id,
                "conversation_id": conversation_id,
                "run_id": run_id,
                "reason": reason,
                "confidence": confidence,
                "details": json.dumps(details or {}),
            },
        )
    return escalation_id


def list_escalations(*, tenant_id: str, status_filter: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"tenant_id": tenant_id, "limit": limit}
    where = "tenant_id = :tenant_id"
    if status_filter:
        where += " AND status = :status"
        params["status"] = status_filter

    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT id, conversation_id, run_id, reason, confidence, status, details, created_at, updated_at
                FROM escalations
                WHERE {where}
                ORDER BY created_at DESC
                LIMIT :limit
                """
            ),
            params,
        ).mappings().all()
    return [dict(row) for row in rows]


def update_escalation_status(*, tenant_id: str, escalation_id: str, status_value: str) -> bool:
    with _tenant_txn(tenant_id) as conn:
        result = conn.execute(
            text(
                """
                UPDATE escalations
                SET status = :status_value,
                    updated_at = NOW()
                WHERE id = :escalation_id
                  AND tenant_id = :tenant_id
                """
            ),
            {
                "status_value": status_value,
                "escalation_id": escalation_id,
                "tenant_id": tenant_id,
            },
        )
    return result.rowcount > 0


def create_webhook_endpoint(*, tenant_id: str, endpoint_url: str, secret: str) -> str:
    endpoint_id = str(uuid4())
    secret_ciphertext, secret_key_id = encrypt_text(secret)
    stored_secret = f"{secret_key_id}:{secret_ciphertext}"
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO webhook_endpoints (id, tenant_id, endpoint_url, secret, is_active)
                VALUES (:id, :tenant_id, :endpoint_url, :secret, TRUE)
                """
            ),
            {
                "id": endpoint_id,
                "tenant_id": tenant_id,
                "endpoint_url": endpoint_url,
                "secret": stored_secret,
            },
        )
    return endpoint_id


def list_webhook_endpoints(*, tenant_id: str, active_only: bool = True) -> list[dict[str, Any]]:
    where = "tenant_id = :tenant_id"
    if active_only:
        where += " AND is_active = TRUE"
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT id, endpoint_url, is_active, created_at, updated_at
                FROM webhook_endpoints
                WHERE {where}
                ORDER BY created_at DESC
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().all()
    return [dict(row) for row in rows]


def list_webhook_endpoints_for_dispatch(*, tenant_id: str, active_only: bool = True) -> list[dict[str, Any]]:
    where = "tenant_id = :tenant_id"
    if active_only:
        where += " AND is_active = TRUE"
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                f"""
                SELECT id, endpoint_url, secret, is_active, created_at, updated_at
                FROM webhook_endpoints
                WHERE {where}
                ORDER BY created_at DESC
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().all()
    output: list[dict[str, Any]] = []
    for row in rows:
        row_dict = dict(row)
        row_dict["secret"] = _decrypt_webhook_secret(str(row_dict.get("secret", "")))
        output.append(row_dict)
    return output


def _decrypt_webhook_secret(stored_secret: str) -> str:
    if ":" not in stored_secret:
        # Backward compatibility with legacy plaintext rows.
        return stored_secret
    key_id, ciphertext = stored_secret.split(":", 1)
    if not key_id or not ciphertext:
        return stored_secret
    try:
        return decrypt_text(ciphertext, key_id=key_id)
    except Exception:
        return stored_secret


def record_webhook_delivery_attempt(
    *,
    tenant_id: str,
    endpoint_id: str,
    run_id: str,
    event_id: str | None,
    attempt: int,
    status_code: int | None,
    success: bool,
    error_message: str | None = None,
    response_body: str | None = None,
) -> str:
    attempt_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO webhook_delivery_attempts (
                    id, tenant_id, endpoint_id, run_id, event_id, attempt, status_code, success, error_message, response_body
                )
                VALUES (
                    :id, :tenant_id, :endpoint_id, :run_id, :event_id, :attempt, :status_code, :success, :error_message, :response_body
                )
                """
            ),
            {
                "id": attempt_id,
                "tenant_id": tenant_id,
                "endpoint_id": endpoint_id,
                "run_id": run_id,
                "event_id": event_id,
                "attempt": attempt,
                "status_code": status_code,
                "success": success,
                "error_message": error_message,
                "response_body": response_body,
            },
        )
    return attempt_id


def set_rbac_role(*, tenant_id: str, subject: str, role: str) -> str:
    record_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO rbac_users (id, tenant_id, subject, role)
                VALUES (:id, :tenant_id, :subject, :role)
                ON CONFLICT (tenant_id, subject)
                DO UPDATE SET role = EXCLUDED.role, updated_at = NOW()
                """
            ),
            {
                "id": record_id,
                "tenant_id": tenant_id,
                "subject": subject,
                "role": role,
            },
        )
    return record_id


def get_rbac_role(*, tenant_id: str, subject: str) -> str | None:
    with get_engine().connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT role
                FROM rbac_users
                WHERE tenant_id = :tenant_id
                  AND subject = :subject
                LIMIT 1
                """
            ),
            {"tenant_id": tenant_id, "subject": subject},
        ).mappings().first()
    return str(row["role"]) if row else None


def export_tenant_data(*, tenant_id: str, conversation_id: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"tenant_id": tenant_id}
    conversation_clause = ""
    message_clause = ""
    if conversation_id:
        conversation_clause = " AND id = :conversation_id"
        message_clause = " AND conversation_id = :conversation_id"
        params["conversation_id"] = conversation_id

    with _tenant_ro(tenant_id) as conn:
        conversations = conn.execute(
            text(
                f"""
                SELECT id, session_id, status, metadata, retention_expires_at, created_at, updated_at
                FROM conversations
                WHERE tenant_id = :tenant_id{conversation_clause}
                ORDER BY created_at ASC
                """
            ),
            params,
        ).mappings().all()

        messages = conn.execute(
            text(
                """
                SELECT id, conversation_id, sender, content_redacted, role, tokens, agent_name, tool_calls, created_at
                FROM messages
                WHERE tenant_id = :tenant_id
                {message_clause}
                ORDER BY created_at ASC
                """.format(message_clause=message_clause)
            ),
            params,
        ).mappings().all()

    return {
        "tenant_id": tenant_id,
        "conversations": [dict(row) for row in conversations],
        "messages": [dict(row) for row in messages],
    }


def purge_expired_conversations(*, tenant_id: str) -> list[str]:
    deleted_ids: list[str] = []
    with _tenant_txn(tenant_id) as conn:
        rows = conn.execute(
            text(
                """
                SELECT id
                FROM conversations
                WHERE tenant_id = :tenant_id
                  AND retention_expires_at <= NOW()
                """
            ),
            {"tenant_id": tenant_id},
        ).mappings().all()
        for row in rows:
            conversation_id = str(row["id"])
            deleted_ids.append(conversation_id)
            proof_hash = hashlib.sha256(f"{tenant_id}:{conversation_id}:{_utcnow().isoformat()}".encode("utf-8")).hexdigest()
            conn.execute(
                text(
                    """
                    INSERT INTO deletion_proofs (id, tenant_id, conversation_id, proof_hash, metadata)
                    VALUES (:id, :tenant_id, :conversation_id, :proof_hash, CAST(:metadata AS JSONB))
                    """
                ),
                {
                    "id": str(uuid4()),
                    "tenant_id": tenant_id,
                    "conversation_id": conversation_id,
                    "proof_hash": proof_hash,
                    "metadata": json.dumps({"source": "retention_policy"}),
                },
            )
            conn.execute(
                text(
                    """
                    DELETE FROM conversations
                    WHERE id = :conversation_id
                      AND tenant_id = :tenant_id
                    """
                ),
                {"conversation_id": conversation_id, "tenant_id": tenant_id},
            )
    return deleted_ids


def list_deletion_proofs(*, tenant_id: str, limit: int = 100) -> list[dict[str, Any]]:
    with _tenant_ro(tenant_id) as conn:
        rows = conn.execute(
            text(
                """
                SELECT id, conversation_id, proof_hash, deleted_at, metadata
                FROM deletion_proofs
                WHERE tenant_id = :tenant_id
                ORDER BY deleted_at DESC
                LIMIT :limit
                """
            ),
            {"tenant_id": tenant_id, "limit": limit},
        ).mappings().all()
    return [dict(row) for row in rows]


def record_rag_evaluation(
    *,
    tenant_id: str,
    conversation_id: str | None,
    run_id: str | None,
    precision_at_k: float,
    recall_at_k: float,
    mrr: float,
    faithfulness: float,
    relevance: float,
    metadata: dict[str, Any] | None = None,
) -> str:
    evaluation_id = str(uuid4())
    with _tenant_txn(tenant_id) as conn:
        conn.execute(
            text(
                """
                INSERT INTO rag_evaluations (
                    id, tenant_id, conversation_id, run_id,
                    precision_at_k, recall_at_k, mrr, faithfulness, relevance, metadata
                )
                VALUES (
                    :id, :tenant_id, :conversation_id, :run_id,
                    :precision_at_k, :recall_at_k, :mrr, :faithfulness, :relevance, CAST(:metadata AS JSONB)
                )
                """
            ),
            {
                "id": evaluation_id,
                "tenant_id": tenant_id,
                "conversation_id": conversation_id,
                "run_id": run_id,
                "precision_at_k": precision_at_k,
                "recall_at_k": recall_at_k,
                "mrr": mrr,
                "faithfulness": faithfulness,
                "relevance": relevance,
                "metadata": json.dumps(metadata or {}),
            },
        )
    return evaluation_id
