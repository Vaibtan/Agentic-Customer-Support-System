""" Web Search Agent """

from __future__ import annotations

import concurrent.futures
import os

from google.adk import Agent
from google.adk.tools import FunctionTool, transfer_to_agent
from duckduckgo_search import DDGS

from src.logger import logger
from src.models.litellm_model import LiteLLMModel
from src.services.agent_model_config import resolve_agent_model
from src.services.resilience import call_with_resilience_sync

_SEARCH_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ddg-search"
)
_SEARCH_TIMEOUT_S = int(os.getenv("WEB_SEARCH_TIMEOUT_S", "15"))


def _search_sync(query: str) -> list[dict[str, object]]:
    """Run DuckDuckGo search with resilience (runs inside thread pool)."""
    return call_with_resilience_sync(
        service_name="duckduckgo",
        operation_name="web_search",
        fn=lambda: list(DDGS().text(query, max_results=5)),
    )


def web_search(query: str) -> str:
    """
    Search the web for the given query.

    The duckduckgo-search library is synchronous. To avoid blocking the
    event loop when called from ADK's async runner, the HTTP work is
    submitted to a dedicated thread pool.

    Args:
        query: The search query.

    Returns:
        String containing search results.
    """
    try:
        logger.info("Searching web for: %s", query)
        future = _SEARCH_POOL.submit(_search_sync, query)
        results = future.result(timeout=_SEARCH_TIMEOUT_S)
        return str(results)
    except Exception as e:
        return f"Error searching web: {e}"

def init_web_agent(name: str, prompt: str, description: str = "") -> Agent:
    model_name = resolve_agent_model(name, default_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"))
    model = LiteLLMModel(model=model_name, agent_name=name)
    
    agent = Agent(
        name=name,
        description=description or "Web search agent that finds information from the internet",
        tools=[FunctionTool(web_search), FunctionTool(transfer_to_agent)],
        instruction=prompt,
        model=model
    )
    
    return agent

