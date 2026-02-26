"""add adk session persistence tables

Revision ID: 0002_adk_session_storage
Revises: 0001_baseline_schema
Create Date: 2026-02-25
"""

from __future__ import annotations

from alembic import op


revision = "0002_adk_session_storage"
down_revision = "0001_baseline_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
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
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS adk_app_state (
            app_name TEXT NOT NULL,
            key TEXT NOT NULL,
            value JSONB NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (app_name, key)
        )
        """
    )
    op.execute(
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
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_adk_sessions_user
        ON adk_sessions(app_name, user_id, last_update_time DESC)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_adk_sessions_user")
    op.execute("DROP TABLE IF EXISTS adk_user_state")
    op.execute("DROP TABLE IF EXISTS adk_app_state")
    op.execute("DROP TABLE IF EXISTS adk_sessions")

