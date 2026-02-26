from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text

from src.core.db import get_engine


TENANT_SCOPED_TABLES = (
    "conversations",
    "messages",
    "runs",
    "deletion_log",
    "prompt_versions",
    "tenant_quotas",
    "tenant_usage_daily",
    "audit_logs",
    "escalations",
    "webhook_endpoints",
    "webhook_delivery_attempts",
    "deletion_proofs",
    "rbac_users",
    "rag_evaluations",
)


@dataclass(frozen=True)
class RLSApplyResult:
    tables_applied: list[str]


def apply_tenant_rls_policies() -> RLSApplyResult:
    """
    Enable strict tenant-aware RLS policies.

    Policy requires ``app.tenant_id`` to be set on every connection via
    ``SET LOCAL app.tenant_id = '<tenant_id>'``.  If the setting is absent
    the row is **denied** — there is no NULL-bypass fallback.

    The application layer must call :func:`set_tenant_on_connection` inside
    every transaction that touches tenant-scoped tables.
    """

    applied: list[str] = []
    with get_engine().begin() as conn:
        for table_name in TENANT_SCOPED_TABLES:
            conn.execute(text(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"DROP POLICY IF EXISTS tenant_isolation_policy ON {table_name}"))
            conn.execute(
                text(
                    f"""
                    CREATE POLICY tenant_isolation_policy
                    ON {table_name}
                    USING (
                        tenant_id = current_setting('app.tenant_id', true)
                    )
                    WITH CHECK (
                        tenant_id = current_setting('app.tenant_id', true)
                    )
                    """
                )
            )
            applied.append(table_name)
    return RLSApplyResult(tables_applied=applied)


def set_tenant_on_connection(conn: object, tenant_id: str) -> None:
    """Set ``app.tenant_id`` on *conn* so RLS policies are enforced.

    Must be called inside an active transaction (``engine.begin()``).
    Uses ``SET LOCAL`` so the setting is automatically cleared at
    transaction end.
    """
    conn.execute(text("SET LOCAL app.tenant_id = :tid"), {"tid": tenant_id})  # type: ignore[union-attr]

