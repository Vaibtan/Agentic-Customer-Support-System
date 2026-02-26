from __future__ import annotations

import pytest

from src.agent_team.sql_agent import run_sql_queries
from src.core.sql_safety import SQLValidationError, default_sql_policy, validate_and_rewrite_sql


def test_validate_rejects_multi_statement() -> None:
    policy = default_sql_policy(max_rows=1000)
    query = "SELECT customer_name FROM tickets; DELETE FROM tickets"
    with pytest.raises(SQLValidationError):
        validate_and_rewrite_sql(query, policy)


def test_validate_rejects_non_allowlisted_table() -> None:
    policy = default_sql_policy(max_rows=1000)
    query = "SELECT * FROM users LIMIT 10"
    with pytest.raises(SQLValidationError):
        validate_and_rewrite_sql(query, policy)


def test_validate_appends_limit_when_missing() -> None:
    policy = default_sql_policy(max_rows=123)
    safe_sql = validate_and_rewrite_sql("SELECT customer_name FROM tickets", policy)
    assert "LIMIT 123" in safe_sql.upper()


def test_run_sql_queries_rejects_unsafe_sql_without_db_call() -> None:
    response = run_sql_queries("DROP TABLE tickets")
    assert response.startswith("Rejected unsafe SQL query")
