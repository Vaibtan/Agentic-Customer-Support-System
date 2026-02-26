from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class BudgetPolicy:
    soft_cost_usd: float
    hard_cost_usd: float
    soft_tokens: int
    hard_tokens: int
    input_cost_per_1k_tokens: float
    output_cost_per_1k_tokens: float


@dataclass(frozen=True)
class BudgetStatus:
    input_tokens: int
    output_tokens: int
    total_tokens: int
    estimated_cost_usd: float
    soft_exceeded: bool
    hard_exceeded: bool


def load_budget_policy() -> BudgetPolicy:
    return BudgetPolicy(
        soft_cost_usd=float(os.getenv("RUN_BUDGET_SOFT_COST_USD", "0.08")),
        hard_cost_usd=float(os.getenv("RUN_BUDGET_HARD_COST_USD", "0.12")),
        soft_tokens=int(os.getenv("RUN_BUDGET_SOFT_TOKENS", "8000")),
        hard_tokens=int(os.getenv("RUN_BUDGET_HARD_TOKENS", "12000")),
        input_cost_per_1k_tokens=float(os.getenv("RUN_BUDGET_INPUT_COST_PER_1K", "0.0025")),
        output_cost_per_1k_tokens=float(os.getenv("RUN_BUDGET_OUTPUT_COST_PER_1K", "0.0100")),
    )


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def evaluate_budget(*, input_text: str, output_text: str, policy: BudgetPolicy | None = None) -> BudgetStatus:
    effective = policy or load_budget_policy()
    input_tokens = estimate_tokens(input_text)
    output_tokens = estimate_tokens(output_text)
    total_tokens = input_tokens + output_tokens
    estimated_cost = (
        (input_tokens / 1000.0) * effective.input_cost_per_1k_tokens
        + (output_tokens / 1000.0) * effective.output_cost_per_1k_tokens
    )
    soft_exceeded = total_tokens > effective.soft_tokens or estimated_cost > effective.soft_cost_usd
    hard_exceeded = total_tokens > effective.hard_tokens or estimated_cost > effective.hard_cost_usd
    return BudgetStatus(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
        estimated_cost_usd=estimated_cost,
        soft_exceeded=soft_exceeded,
        hard_exceeded=hard_exceeded,
    )

