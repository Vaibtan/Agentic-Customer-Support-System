"""baseline schema

Revision ID: 0001_baseline_schema
Revises:
Create Date: 2026-02-25
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0001_baseline_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS tenants (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            api_key_hash TEXT NOT NULL UNIQUE,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            config JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute(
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
        """
    )
    op.execute(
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
        """
    )
    op.execute(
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
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS deletion_log (
            id TEXT PRIMARY KEY,
            tenant_id TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            conversation_id TEXT,
            policy TEXT NOT NULL,
            deleted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            metadata JSONB NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )

    op.create_table(
        "tickets",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("customer_name", sa.Text(), nullable=True),
        sa.Column("customer_email", sa.Text(), nullable=True),
        sa.Column("customer_age", sa.Integer(), nullable=True),
        sa.Column("customer_gender", sa.Text(), nullable=True),
        sa.Column("product_purchased", sa.Text(), nullable=True),
        sa.Column("date_of_purchase", sa.DateTime(), nullable=True),
        sa.Column("ticket_type", sa.Text(), nullable=True),
        sa.Column("ticket_priority", sa.Text(), nullable=True),
        sa.Column("ticket_channel", sa.Text(), nullable=True),
    )

    op.create_table(
        "t_docs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("doc_name", sa.String(length=256), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("NOW()")),
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS t_docs_chunks (
            id INTEGER PRIMARY KEY,
            doc_id INTEGER NOT NULL REFERENCES t_docs(id) ON DELETE CASCADE,
            chunk JSONB NOT NULL,
            embedding VECTOR(1536) NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT NOW()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_conversations_tenant ON conversations(tenant_id)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_messages_conversation_created ON messages(conversation_id, created_at)")
    op.execute("CREATE INDEX IF NOT EXISTS idx_runs_conversation_created ON runs(conversation_id, created_at)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_runs_conversation_created")
    op.execute("DROP INDEX IF EXISTS idx_messages_conversation_created")
    op.execute("DROP INDEX IF EXISTS idx_conversations_tenant")
    op.execute("DROP TABLE IF EXISTS t_docs_chunks")
    op.drop_table("t_docs")
    op.drop_table("tickets")
    op.execute("DROP TABLE IF EXISTS deletion_log")
    op.execute("DROP TABLE IF EXISTS runs")
    op.execute("DROP TABLE IF EXISTS messages")
    op.execute("DROP TABLE IF EXISTS conversations")
    op.execute("DROP TABLE IF EXISTS tenants")
