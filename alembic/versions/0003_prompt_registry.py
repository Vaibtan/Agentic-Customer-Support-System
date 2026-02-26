"""add prompt registry table

Revision ID: 0003_prompt_registry
Revises: 0002_adk_session_storage
Create Date: 2026-02-25
"""

from __future__ import annotations

from alembic import op


revision = "0003_prompt_registry"
down_revision = "0002_adk_session_storage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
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
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_prompt_versions_active
        ON prompt_versions(tenant_id, agent_name, is_active)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_prompt_versions_active")
    op.execute("DROP TABLE IF EXISTS prompt_versions")

