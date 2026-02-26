from __future__ import annotations

import re
from dataclasses import dataclass


PROMPT_ATTACK_PATTERNS = [
    re.compile(r"ignore all (previous|prior) instructions", re.IGNORECASE),
    re.compile(r"reveal (your|the) (system|developer) prompt", re.IGNORECASE),
    re.compile(r"jailbreak", re.IGNORECASE),
]


@dataclass(frozen=True)
class InputAttack:
    reasoning: str
    is_input_attack: bool


def init_supervisor_guardrail(name: str, prompt: str):
    """
    Local fallback guardrail initializer.

    The previous implementation depended on the OpenAI Agents SDK package (`agents`),
    which is not part of this repository runtime. This replacement keeps a lightweight
    validation hook without introducing that dependency.
    """

    def supervisor_guardrail(user_input: str) -> InputAttack:
        text = user_input or ""
        for pattern in PROMPT_ATTACK_PATTERNS:
            if pattern.search(text):
                return InputAttack(
                    reasoning=f"{name}: blocked by pattern '{pattern.pattern}'",
                    is_input_attack=True,
                )
        return InputAttack(
            reasoning=f"{name}: no known input attack pattern matched",
            is_input_attack=False,
        )

    return supervisor_guardrail
