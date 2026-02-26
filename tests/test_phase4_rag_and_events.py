from __future__ import annotations

from src.services.adk_event_mapper import map_adk_inner_event
from src.services.agentic_rag import Citation, RetrievalChunk, run_agentic_rag
from src.services.rag_eval import evaluate_rag_result, mean_reciprocal_rank, precision_at_k, recall_at_k


def test_adk_event_mapper_is_deterministic() -> None:
    first = map_adk_inner_event(
        run_id="run-1",
        sequence=3,
        adk_event={"kind": "tool", "author": "database_agent", "tool_name": "run_sql_queries", "args": {"q": "x"}},
    )
    second = map_adk_inner_event(
        run_id="run-1",
        sequence=3,
        adk_event={"kind": "tool", "author": "database_agent", "tool_name": "run_sql_queries", "args": {"q": "x"}},
    )
    assert first.event_type == "tool_call"
    assert first.payload["tool_name"] == "run_sql_queries"
    assert first.deterministic_event_id == second.deterministic_event_id


def test_rag_eval_metrics() -> None:
    retrieved = ["a", "b", "c", "d"]
    relevant = ["b", "d"]
    assert precision_at_k(retrieved, relevant, 2) == 0.5
    assert recall_at_k(retrieved, relevant, 2) == 0.5
    assert mean_reciprocal_rank(retrieved, relevant) == 0.5

    evaluated = evaluate_rag_result(
        query="battery issue phone",
        answer_text="battery troubleshooting steps for phone with citations",
        retrieved_ids=retrieved,
        relevant_ids=relevant,
        citations=["b", "d"],
        k=3,
    )
    assert evaluated.precision_at_k >= 0.0
    assert evaluated.recall_at_k >= 0.0
    assert evaluated.mrr > 0.0
    assert evaluated.faithfulness > 0.0
    assert evaluated.relevance > 0.0


def test_agentic_rag_is_bounded_and_returns_citations(monkeypatch) -> None:
    rounds: dict[str, int] = {"count": 0}

    def fake_call_with_resilience_sync(*, fn, **kwargs):  # type: ignore[no-untyped-def]
        call_kwargs = {key: value for key, value in kwargs.items() if key not in {"service_name", "operation_name"}}
        return fn(**call_kwargs)

    def fake_vector_retrieve(query: str, *, top_k: int, filters=None):  # type: ignore[no-untyped-def]
        rounds["count"] += 1
        if rounds["count"] == 1:
            return [
                RetrievalChunk(
                    chunk_id="c1",
                    text="short unrelated text",
                    score=0.01,
                    citation=Citation(document_id="doc-1", page_number=1, section_title="intro", chunk_id="c1"),
                )
            ]
        return [
            RetrievalChunk(
                chunk_id="c2",
                text="battery troubleshooting steps for overheating battery issue",
                score=0.45,
                citation=Citation(document_id="doc-2", page_number=2, section_title="battery", chunk_id="c2"),
            ),
            RetrievalChunk(
                chunk_id="c3",
                text="additional phone battery diagnostics and safety steps",
                score=0.42,
                citation=Citation(document_id="doc-2", page_number=3, section_title="battery", chunk_id="c3"),
            ),
        ]

    def fake_keyword_retrieve(query: str, *, top_k: int, filters=None):  # type: ignore[no-untyped-def]
        return []

    def fake_sufficiency_check(chunks):  # type: ignore[no-untyped-def]
        return (rounds["count"] >= 2, 0.7 if rounds["count"] >= 2 else 0.1)

    monkeypatch.setattr("src.services.agentic_rag.call_with_resilience_sync", fake_call_with_resilience_sync)
    monkeypatch.setattr("src.services.agentic_rag._vector_retrieve", fake_vector_retrieve)
    monkeypatch.setattr("src.services.agentic_rag._keyword_retrieve", fake_keyword_retrieve)
    monkeypatch.setattr("src.services.agentic_rag._sufficiency_check", fake_sufficiency_check)

    result = run_agentic_rag(query="battery troubleshooting", top_k=4, max_rounds=3)
    assert result.retrieval_rounds <= 3
    assert result.sufficient is True
    assert result.confidence >= 0.2
    assert len(result.citations) >= 1
    assert result.citations[0].document_id.startswith("doc-")
