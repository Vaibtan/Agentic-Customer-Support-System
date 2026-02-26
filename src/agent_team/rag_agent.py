"""RAG / Knowledge Base Agent."""

from __future__ import annotations

import json
import os

from google.adk import Agent
from google.adk.tools import FunctionTool, transfer_to_agent

from src.logger import get_logger
from src.models.litellm_model import LiteLLMModel
from src.services.agent_model_config import resolve_agent_model
from src.services.agentic_rag import run_agentic_rag


log = get_logger(__name__)
MAX_TOP_K = int(os.getenv("RAG_TOP_K_MAX", "20"))
DEFAULT_TOP_K = int(os.getenv("RAG_TOP_K_DEFAULT", "5"))


def _clamp_top_k(value: int) -> int:
    return max(1, min(value, MAX_TOP_K))


def retriever_tool(query: str, top_k: int = DEFAULT_TOP_K) -> str:
    """
    Retrieve knowledge-base evidence using the shared agentic RAG pipeline.
    """
    clamped_top_k = _clamp_top_k(top_k)
    rag_result = run_agentic_rag(query=query, top_k=clamped_top_k, max_rounds=3)
    payload = {
        "answer_text": rag_result.answer_text,
        "sufficient": rag_result.sufficient,
        "confidence": rag_result.confidence,
        "retrieval_rounds": rag_result.retrieval_rounds,
        "citations": [
            {
                "document_id": citation.document_id,
                "page_number": citation.page_number,
                "section_title": citation.section_title,
                "chunk_id": citation.chunk_id,
            }
            for citation in rag_result.citations
        ],
        "chunks": [
            {
                "chunk_id": chunk.chunk_id,
                "score": chunk.score,
                "text": chunk.text,
            }
            for chunk in rag_result.chunks
        ],
    }
    log.info("rag_retriever_tool_completed", top_k=clamped_top_k, sufficient=rag_result.sufficient, confidence=rag_result.confidence)
    return json.dumps(payload, ensure_ascii=True)


def init_rag_agent(name: str, prompt: str, description: str = "") -> Agent:
    model_name = resolve_agent_model(name, default_model=os.getenv("OPENAI_MODEL", "gpt-4o"))
    model = LiteLLMModel(model=model_name, agent_name=name)

    return Agent(
        name=name,
        description=description or "Knowledge base agent that answers technical questions about devices and products from documentation",
        instruction=prompt,
        tools=[FunctionTool(retriever_tool), FunctionTool(transfer_to_agent)],
        model=model,
    )
