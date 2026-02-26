from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import text

import openai

from src.core.db import get_engine
from src.logger import get_logger
from src.observability import add_rag_stage_cost, increment_rag_iterations, observe_rag_stage_duration
from src.services.budget import estimate_tokens
from src.services.rag_eval import evaluate_rag_result
from src.services.resilience import call_with_resilience_sync


def generate_embeddings(text: str, model_name: str) -> list[float] | None:
    """Generate an embedding vector using the OpenAI embeddings API."""
    try:
        response = openai.embeddings.create(model=model_name, input=text)
        return response.data[0].embedding
    except Exception:
        log.exception("embedding_generation_failed", model=model_name)
        return None


log = get_logger(__name__)


@dataclass(frozen = True)
class Citation:
    document_id: str
    page_number: int | None
    section_title: str | None
    chunk_id: str


@dataclass(frozen = True)
class RetrievalChunk:
    chunk_id: str
    text: str
    score: float
    citation: Citation


@dataclass(frozen = True)
class RagPipelineResult:
    answer_text: str
    citations: list[Citation]
    chunks: list[RetrievalChunk]
    decomposition: list[str]
    retrieval_rounds: int
    sufficient: bool
    confidence: float
    metadata: dict[str, Any]


def _decompose_query(query: str) -> list[str]:
    normalized = query.replace(" and ", "|").replace(",", "|")
    parts = [part.strip() for part in normalized.split("|") if part.strip()]
    return parts[:4] if parts else [query]


def _vector_literal(embedding: list[float]) -> str:
    return "[" + ",".join(f"{value:.8f}" for value in embedding) + "]"


def _metadata_clauses(filters: dict[str, str] | None, params: dict[str, Any]) -> str:
    if not filters: return ""
    clauses: list[str] = []
    key_pattern = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
    for idx, (key, value) in enumerate(filters.items()):
        if not key_pattern.fullmatch(key): continue
        param_key = f"meta_{idx}"
        params[param_key] = value
        clauses.append(f"AND (chunk->>'{key}') = :{param_key}")
    return " " + " ".join(clauses)


def _vector_retrieve(query: str, *, top_k: int, filters: dict[str, str] | None = None) -> list[RetrievalChunk]:
    embedding = generate_embeddings(query, model_name=os.getenv("OPENAI_EMBEDDINGS", "text-embedding-3-small"))
    if not embedding: return []
    params: dict[str, Any] = {"embedding": _vector_literal(embedding), "top_k": top_k}
    metadata_sql = _metadata_clauses(filters, params)
    sql_query = text(
        f"""
        SELECT id, chunk, (embedding <#> :embedding::vector) AS distance
        FROM t_docs_chunks
        WHERE 1=1
        {metadata_sql}
        ORDER BY embedding <#> :embedding::vector
        LIMIT :top_k
        """
    )
    with get_engine(readonly=True).connect() as conn:
        rows = conn.execute(sql_query, params).mappings().all()
    output: list[RetrievalChunk] = []
    for row in rows:
        chunk_payload = row["chunk"] if isinstance(row["chunk"], dict) else {}
        text_content = str(chunk_payload.get("text", chunk_payload))
        citation = Citation(
            document_id = str(chunk_payload.get("document_id", chunk_payload.get("doc_id", "unknown"))),
            page_number = int(chunk_payload["page_number"]) if isinstance(chunk_payload.get("page_number"), int) else None,
            section_title = str(chunk_payload.get("section_title")) if chunk_payload.get("section_title") else None,
            chunk_id=str(row["id"]),
        )
        distance = float(row["distance"]) if row["distance"] is not None else 1.0
        score = max(0.0, 1.0 - distance)
        output.append(RetrievalChunk(chunk_id=str(row["id"]), text=text_content, score=score, citation=citation))
    return output


def _keyword_retrieve(query: str, *, top_k: int, filters: dict[str, str] | None = None) -> list[RetrievalChunk]:
    params: dict[str, Any] = {"query": query, "top_k": top_k}
    metadata_sql = _metadata_clauses(filters, params)
    sql_query = text(
        f"""
        SELECT id, chunk,
               ts_rank(to_tsvector('english', chunk::text), plainto_tsquery('english', :query)) AS rank
        FROM t_docs_chunks
        WHERE to_tsvector('english', chunk::text) @@ plainto_tsquery('english', :query)
        {metadata_sql}
        ORDER BY rank DESC
        LIMIT :top_k
        """
    )
    with get_engine(readonly=True).connect() as conn:
        rows = conn.execute(sql_query, params).mappings().all()
    output: list[RetrievalChunk] = []
    for row in rows:
        chunk_payload = row["chunk"] if isinstance(row["chunk"], dict) else {}
        text_content = str(chunk_payload.get("text", chunk_payload))
        citation = Citation(
            document_id=str(chunk_payload.get("document_id", chunk_payload.get("doc_id", "unknown"))),
            page_number=int(chunk_payload["page_number"]) if isinstance(chunk_payload.get("page_number"), int) else None,
            section_title=str(chunk_payload.get("section_title")) if chunk_payload.get("section_title") else None,
            chunk_id=str(row["id"]),
        )
        rank = float(row["rank"]) if row["rank"] is not None else 0.0
        output.append(RetrievalChunk(chunk_id=str(row["id"]), text=text_content, score=rank, citation=citation))
    return output


def _rrf_fuse(vector_chunks: list[RetrievalChunk], keyword_chunks: list[RetrievalChunk], *, k: int = 60) -> list[RetrievalChunk]:
    ranked: dict[str, tuple[float, RetrievalChunk]] = {}

    def _add(chunks: list[RetrievalChunk]) -> None:
        for idx, chunk in enumerate(chunks, start=1):
            rrf_score = 1.0 / float(k + idx)
            existing = ranked.get(chunk.chunk_id)
            if existing: ranked[chunk.chunk_id] = (existing[0] + rrf_score, existing[1])
            else: ranked[chunk.chunk_id] = (rrf_score, chunk)
    _add(vector_chunks)
    _add(keyword_chunks)
    combined = sorted(ranked.values(), key=lambda item: item[0], reverse=True)
    return [RetrievalChunk(chunk_id=chunk.chunk_id, text=chunk.text, score=score, citation=chunk.citation) for score, chunk in combined]


def _rerank(query: str, chunks: list[RetrievalChunk], *, top_n: int) -> list[RetrievalChunk]:
    query_terms = {term.lower() for term in query.split() if term.strip()}
    if not query_terms: return chunks[:top_n]
    reranked: list[tuple[float, RetrievalChunk]] = []
    for chunk in chunks:
        chunk_terms = {term.lower() for term in chunk.text.split() if term.strip()}
        overlap = len(query_terms.intersection(chunk_terms))
        score = chunk.score + (0.05 * overlap)
        reranked.append((score, chunk))
    reranked.sort(key=lambda item: item[0], reverse=True)
    return [RetrievalChunk(chunk_id = chunk.chunk_id, text = chunk.text, score = score, \
        citation = chunk.citation) for score, chunk in reranked[:top_n]]


def _sufficiency_check(chunks: list[RetrievalChunk]) -> tuple[bool, float]:
    if not chunks: return False, 0.0
    top_score = max(chunk.score for chunk in chunks)
    confidence = min(1.0, max(0.0, top_score))
    sufficient = len(chunks) >= 2 and confidence >= 0.6
    return sufficient, confidence


def _synthesize_answer(query: str, chunks: list[RetrievalChunk]) -> str:
    if not chunks: return "I could not find relevant knowledge base information for this request."
    lines = [f"Answer summary for: {query}"]
    for idx, chunk in enumerate(chunks[:3], start=1):
        citation = chunk.citation
        cite = f"[doc={citation.document_id}, page={citation.page_number}, section={citation.section_title}, chunk={citation.chunk_id}]"
        lines.append(f"{idx}. {chunk.text[:220]} {cite}")
    return "\n".join(lines)


def run_agentic_rag(*, query: str, top_k: int = 8, max_rounds: int = 3, \
    metadata_filters: dict[str, str] | None = None) -> RagPipelineResult:
    top_k = min(max(top_k, 1), 20)
    max_rounds = min(max(max_rounds, 1), 3)
    decomposition_start = time.perf_counter()
    sub_queries = _decompose_query(query)
    observe_rag_stage_duration(stage="decompose", strategy="rule_based", duration_seconds=time.perf_counter() - decomposition_start)
    add_rag_stage_cost(stage="decompose", cost_usd=0.0)
    current_query = query
    rounds = 0
    selected_chunks: list[RetrievalChunk] = []
    confidence = 0.0
    sufficient = False
    relevant_reference_ids: list[str] = []
    while rounds < max_rounds:
        rounds += 1
        if rounds <= len(sub_queries): current_query = sub_queries[rounds - 1]
        else: current_query = f"{query} troubleshooting details round {rounds}"
        retrieve_start = time.perf_counter()
        vector_chunks = call_with_resilience_sync(service_name="database", \
            operation_name="rag_vector_retrieve", fn=_vector_retrieve, query=current_query, \
                top_k=top_k, filters=metadata_filters)
        keyword_chunks = call_with_resilience_sync(service_name="database", \
            operation_name="rag_keyword_retrieve", fn=_keyword_retrieve, query=current_query, \
                top_k=top_k, filters=metadata_filters)
        for chunk in keyword_chunks:
            if chunk.chunk_id not in relevant_reference_ids:
                relevant_reference_ids.append(chunk.chunk_id)
        fused = _rrf_fuse(vector_chunks, keyword_chunks)
        observe_rag_stage_duration(stage="retrieve", strategy="hybrid_rrf", duration_seconds=time.perf_counter() - retrieve_start)
        add_rag_stage_cost(stage="retrieve", cost_usd=0.0)
        rerank_start = time.perf_counter()
        reranked = _rerank(query, fused, top_n=top_k)
        observe_rag_stage_duration(stage="rerank", strategy="lexical_overlap", duration_seconds=time.perf_counter() - rerank_start)
        add_rag_stage_cost(stage="rerank", cost_usd=0.0)
        sufficiency_start = time.perf_counter()
        sufficient, confidence = _sufficiency_check(reranked)
        observe_rag_stage_duration(stage = "sufficiency", strategy = \
            "heuristic_classifier", duration_seconds = time.perf_counter() - sufficiency_start)
        add_rag_stage_cost(stage = "sufficiency", cost_usd = 0.0)
        selected_chunks = reranked
        if sufficient: increment_rag_iterations(status = "sufficient", count = rounds); break
    if not sufficient: increment_rag_iterations(status = "insufficient", count = rounds)
    synth_start = time.perf_counter()
    answer_text = _synthesize_answer(query, selected_chunks)
    observe_rag_stage_duration(stage = "synthesis", strategy = "extractive", duration_seconds = time.perf_counter() - synth_start)
    add_rag_stage_cost(stage = "synthesis", cost_usd = (estimate_tokens(answer_text) / 1000.0) * 0.002)
    eval_result = evaluate_rag_result(query = query, answer_text = answer_text,
        retrieved_ids = [chunk.chunk_id for chunk in selected_chunks],
        relevant_ids = relevant_reference_ids[: max(1, min(5, len(relevant_reference_ids)))],
        citations = [chunk.citation.chunk_id for chunk in selected_chunks[:3]],
        k = min(top_k, 5),
    )
    metadata = {"precision_at_k": eval_result.precision_at_k, \
        "recall_at_k": eval_result.recall_at_k, "mrr": eval_result.mrr, \
            "faithfulness": eval_result.faithfulness, "relevance": eval_result.relevance}
    return RagPipelineResult(answer_text = answer_text, citations = [chunk.citation for \
        chunk in selected_chunks[:3]], chunks = selected_chunks, decomposition = sub_queries, \
            retrieval_rounds = rounds, sufficient = sufficient, confidence = confidence, metadata = metadata)