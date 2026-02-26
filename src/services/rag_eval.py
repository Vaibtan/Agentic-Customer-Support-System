from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class RagEvaluationResult:
    precision_at_k: float
    recall_at_k: float
    mrr: float
    faithfulness: float
    relevance: float


def precision_at_k(retrieved_ids: Sequence[str], relevant_ids: Sequence[str], k: int) -> float:
    if k <= 0:
        return 0.0
    top_k = list(retrieved_ids[:k])
    if not top_k:
        return 0.0
    relevant = set(relevant_ids)
    hits = sum(1 for doc_id in top_k if doc_id in relevant)
    return hits / float(k)


def recall_at_k(retrieved_ids: Sequence[str], relevant_ids: Sequence[str], k: int) -> float:
    relevant = set(relevant_ids)
    if not relevant:
        return 0.0
    top_k = set(retrieved_ids[:k])
    hits = len(top_k.intersection(relevant))
    return hits / float(len(relevant))


def mean_reciprocal_rank(retrieved_ids: Sequence[str], relevant_ids: Sequence[str]) -> float:
    relevant = set(relevant_ids)
    if not relevant:
        return 0.0
    for idx, doc_id in enumerate(retrieved_ids, start=1):
        if doc_id in relevant:
            return 1.0 / float(idx)
    return 0.0


def simple_faithfulness(answer_text: str, citations: Sequence[str]) -> float:
    if not answer_text.strip():
        return 0.0
    if not citations:
        return 0.0
    return min(1.0, 0.6 + (0.1 * min(len(citations), 4)))


def simple_relevance(query: str, answer_text: str) -> float:
    query_terms = {token.lower() for token in query.split() if token.strip()}
    if not query_terms:
        return 0.0
    answer_terms = {token.lower() for token in answer_text.split() if token.strip()}
    overlap = len(query_terms.intersection(answer_terms))
    return min(1.0, overlap / float(max(1, len(query_terms))))


def evaluate_rag_result(
    *,
    query: str,
    answer_text: str,
    retrieved_ids: Sequence[str],
    relevant_ids: Sequence[str],
    citations: Sequence[str],
    k: int = 5,
) -> RagEvaluationResult:
    return RagEvaluationResult(
        precision_at_k=precision_at_k(retrieved_ids, relevant_ids, k),
        recall_at_k=recall_at_k(retrieved_ids, relevant_ids, k),
        mrr=mean_reciprocal_rank(retrieved_ids, relevant_ids),
        faithfulness=simple_faithfulness(answer_text, citations),
        relevance=simple_relevance(query, answer_text),
    )
