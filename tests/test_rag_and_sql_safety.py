from __future__ import annotations

from src.agent_team.rag_agent import _clamp_top_k
from src.core.sql_safety import default_sql_policy


def test_rag_top_k_clamp_bounds() -> None:
    assert _clamp_top_k(-10) == 1
    assert _clamp_top_k(0) == 1
    assert _clamp_top_k(5) == 5
    assert _clamp_top_k(999) <= 20


def test_default_sql_policy_contains_tickets_allowlist() -> None:
    policy = default_sql_policy()
    assert "tickets" in policy.allowed_tables
    assert "id" in policy.allowed_tables["tickets"]
