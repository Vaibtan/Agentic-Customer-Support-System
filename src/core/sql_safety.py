from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

import yaml

try:
    import sqlglot
    from sqlglot import exp
    from sqlglot.errors import ParseError

    SQLGLOT_AVAILABLE = True
except ModuleNotFoundError:  # pragma: no cover - depends on runtime environment
    sqlglot = None
    exp = None
    ParseError = Exception
    SQLGLOT_AVAILABLE = False


class SQLValidationError(ValueError):
    """Raised when a SQL query violates the safety policy."""


BLOCKED_SCHEMAS = {"pg_catalog", "information_schema"}
DEFAULT_ALLOWED_FUNCTIONS = {
    "abs",
    "avg",
    "cast",
    "coalesce",
    "count",
    "date_trunc",
    "max",
    "min",
    "round",
    "sum",
    "upper",
    "lower",
}


@dataclass(frozen=True)
class SQLPolicy:
    allowed_tables: dict[str, set[str]]
    allowed_functions: set[str]
    max_rows: int


def _normalize_identifier(value: str | None) -> str:
    if not value:
        return ""
    return value.strip('"').lower()


def _load_ticket_columns(schema_path: str = "config/schema.yml") -> set[str]:
    path = Path(schema_path)
    if not path.exists():
        return {
            "customer_name",
            "customer_email",
            "customer_age",
            "customer_gender",
            "product_purchased",
            "date_of_purchase",
            "ticket_type",
            "ticket_priority",
            "ticket_channel",
        }

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    schema = data.get("schema", {})
    if not isinstance(schema, dict):
        return set()
    return {_normalize_identifier(column) for column in schema.keys()}


def default_sql_policy(max_rows: int = 1000) -> SQLPolicy:
    ticket_columns = _load_ticket_columns()
    ticket_columns.add("id")
    return SQLPolicy(
        allowed_tables={"tickets": ticket_columns},
        allowed_functions=set(DEFAULT_ALLOWED_FUNCTIONS),
        max_rows=max_rows,
    )


def _validate_table_access(
    statement: exp.Expression,
    allowed_tables: dict[str, set[str]],
) -> dict[str, str]:
    alias_to_table: dict[str, str] = {}

    for table in statement.find_all(exp.Table):
        table_name = _normalize_identifier(table.name)
        schema_name = _normalize_identifier(table.db)

        if schema_name in BLOCKED_SCHEMAS:
            raise SQLValidationError(f"Access to schema '{schema_name}' is not allowed")

        if table_name not in allowed_tables:
            raise SQLValidationError(f"Table '{table_name}' is not allowlisted")

        alias_or_name = _normalize_identifier(table.alias_or_name)
        alias_to_table[alias_or_name or table_name] = table_name

    return alias_to_table


def _validate_column_access(
    statement: exp.Expression,
    allowed_tables: dict[str, set[str]],
    alias_to_table: dict[str, str],
) -> None:
    for column in statement.find_all(exp.Column):
        col_name = _normalize_identifier(column.name)
        if col_name == "*":
            raise SQLValidationError("SELECT * is not allowed; request explicit allowlisted columns")

        table_ref = _normalize_identifier(column.table)
        if table_ref:
            table_name = alias_to_table.get(table_ref, table_ref)
            allowed_cols = allowed_tables.get(table_name)
            if not allowed_cols or col_name not in allowed_cols:
                raise SQLValidationError(
                    f"Column '{column.sql()}' is not allowlisted for table '{table_name}'"
                )
            continue

        if not _column_allowed_in_any_table(col_name, allowed_tables.values()):
            raise SQLValidationError(f"Column '{col_name}' is not allowlisted")


def _column_allowed_in_any_table(col_name: str, allowed_columns: Iterable[set[str]]) -> bool:
    return any(col_name in columns for columns in allowed_columns)


def _validate_functions(statement: exp.Expression, allowed_functions: set[str]) -> None:
    for func in statement.find_all(exp.Func):
        func_name = _normalize_identifier(func.sql_name())
        if func_name and func_name not in allowed_functions:
            raise SQLValidationError(f"Function '{func_name}' is not allowlisted")


def _validate_and_rewrite_sql_fallback(query: str, policy: SQLPolicy) -> str:
    normalized = query.strip()
    lowered = normalized.lower()
    if ";" in lowered.rstrip(";"):
        raise SQLValidationError("Exactly one SQL statement is allowed")
    if not lowered.startswith("select "):
        raise SQLValidationError("Only SELECT statements are allowed")

    blocked_keywords = [
        " union ",
        " update ",
        " delete ",
        " insert ",
        " drop ",
        " alter ",
        " create ",
        " truncate ",
        " information_schema",
        " pg_catalog",
    ]
    if any(keyword in f" {lowered} " for keyword in blocked_keywords):
        raise SQLValidationError("Query contains blocked keywords or schemas")
    if re.search(r"\bselect\s+\*\s+from\b", lowered):
        raise SQLValidationError("SELECT * is not allowed; request explicit allowlisted columns")

    table_match = re.search(r"\bfrom\s+([a-zA-Z_][a-zA-Z0-9_]*)", lowered)
    if not table_match:
        raise SQLValidationError("Unable to parse table name")
    table_name = _normalize_identifier(table_match.group(1))
    if table_name not in policy.allowed_tables:
        raise SQLValidationError(f"Table '{table_name}' is not allowlisted")

    has_limit = re.search(r"\blimit\s+\d+\b", lowered) is not None
    if not has_limit:
        normalized = f"{normalized.rstrip(';')} LIMIT {policy.max_rows}"

    return normalized


def validate_and_rewrite_sql(query: str, policy: SQLPolicy) -> str:
    if not query or not query.strip():
        raise SQLValidationError("Query is empty")

    if not SQLGLOT_AVAILABLE:
        return _validate_and_rewrite_sql_fallback(query, policy)

    try:
        statements = sqlglot.parse(query, read="postgres")
    except ParseError as exc:
        raise SQLValidationError(f"SQL parse failed: {exc}") from exc

    if len(statements) != 1:
        raise SQLValidationError("Exactly one SQL statement is allowed")

    statement = statements[0]
    if not isinstance(statement, exp.Select):
        raise SQLValidationError("Only SELECT statements are allowed")

    with_clause = statement.args.get("with")
    if with_clause and with_clause.args.get("recursive"):
        raise SQLValidationError("Recursive CTEs are not allowed")

    if next(statement.find_all(exp.Union), None) is not None:
        raise SQLValidationError("UNION queries are not allowed")

    alias_to_table = _validate_table_access(statement, policy.allowed_tables)
    _validate_column_access(statement, policy.allowed_tables, alias_to_table)
    _validate_functions(statement, policy.allowed_functions)

    if statement.args.get("limit") is None:
        statement = statement.limit(policy.max_rows)

    return statement.sql(dialect="postgres")
