from __future__ import annotations

import pytest

from src.services.budget import BudgetPolicy, estimate_tokens, evaluate_budget


def test_estimate_tokens_has_floor() -> None:
    assert estimate_tokens("") == 0
    assert estimate_tokens("a") == 1


def test_evaluate_budget_sets_soft_and_hard_flags() -> None:
    policy = BudgetPolicy(
        soft_cost_usd=0.001,
        hard_cost_usd=0.002,
        soft_tokens=5,
        hard_tokens=10,
        input_cost_per_1k_tokens=1.0,
        output_cost_per_1k_tokens=1.0,
    )
    status = evaluate_budget(input_text="1234567890", output_text="1234567890", policy=policy)
    assert status.soft_exceeded is True
    assert status.hard_exceeded is True
