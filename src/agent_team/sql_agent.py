from google.adk import Agent
from google.adk.tools import FunctionTool, transfer_to_agent
from src.models.litellm_model import LiteLLMModel
import os

from sqlalchemy import text

from src.logger import logger
from src.core.db import get_engine
from src.core.sql_safety import SQLValidationError, default_sql_policy, validate_and_rewrite_sql
from src.services.agent_model_config import resolve_agent_model
from src.services.resilience import call_with_resilience_sync


MAX_SQL_ROWS = int(os.getenv("SQL_AGENT_MAX_ROWS", "1000"))
SQL_TIMEOUT_MS = int(os.getenv("SQL_AGENT_STATEMENT_TIMEOUT_MS", "5000"))
SQL_POLICY = default_sql_policy(max_rows=MAX_SQL_ROWS)


def run_sql_queries(query: str) -> str:
    
    """
    Use this function to run SQL queries on the Tickets Database
    Provide a SQL query to this tool based on the user's request
    
    args:
        query (str): SQL query to run on the DB
    
    returns:
        str: Output of the Query
    """
    
    try:
        logger.info("Calling SQL tool")

        safe_query = validate_and_rewrite_sql(query=query, policy=SQL_POLICY)
        def _execute_query() -> list[tuple[object, ...]]:
            engine = get_engine(readonly=True)
            with engine.begin() as conn:
                conn.execute(text(f"SET LOCAL statement_timeout = {SQL_TIMEOUT_MS}"))
                result = conn.execute(text(safe_query))
                return result.all() if result else []

        rows = call_with_resilience_sync(
            service_name="database",
            operation_name="sql_query",
            fn=_execute_query,
        )

        logger.info("Query Executed safely")

        return str(rows) if rows else "No results found"
    except SQLValidationError as exc:
        logger.warning("SQL query rejected by validator: %s", exc)
        return f"Rejected unsafe SQL query: {exc}"
    except Exception as e:
        logger.exception("SQL tool execution failed")
        return f"Error executing query: {e}"
    
    
def init_sql_agent(name: str, prompt: str, description: str = "") -> Agent:
    model_name = resolve_agent_model(name, default_model=os.getenv("OPENAI_MODEL", "gpt-4o"))
    model = LiteLLMModel(model=model_name, agent_name=name)
    
    agent = Agent(
        name=name,
        description=description or "Database agent that retrieves information about support tickets using SQL queries",
        tools=[FunctionTool(run_sql_queries), FunctionTool(transfer_to_agent)],
        instruction=prompt,
        model=model
    )
    
    return agent

