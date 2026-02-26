from __future__ import annotations

import os
from dataclasses import dataclass

from src.agent_team.guardrails.input_rails import init_supervisor_guardrail
from src.core.redaction import redact_pii


@dataclass(frozen=True)
class GuardrailDecision:
    allowed: bool
    reason: str


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def evaluate_input_guardrail(user_input: str) -> GuardrailDecision:
    if not _truthy(os.getenv("ENABLE_INPUT_GUARDRAIL", "true")):
        return GuardrailDecision(allowed=True, reason="input_guardrail_disabled")

    guardrail = init_supervisor_guardrail("supervisor_guardrail", "Prompt attack detector")
    result = guardrail(user_input)
    if result.is_input_attack:
        return GuardrailDecision(allowed=False, reason=result.reasoning)
    return GuardrailDecision(allowed=True, reason=result.reasoning)


def postprocess_output_text(text: str) -> str:
    if not _truthy(os.getenv("ENABLE_OUTPUT_PII_POSTPROCESSOR", "true")):
        return text
    return redact_pii(text)

