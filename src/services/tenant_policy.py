from __future__ import annotations

import json
import os

from src.services.storage import get_tenant_quota


DEFAULT_MODEL_BY_TIER: dict[str, str] = {
    "standard": "gpt-4o-mini",
    "premium": "gpt-4o",
    "enterprise": "gpt-4o",
}


def _parse_allowlists() -> dict[str, list[str]]:
    raw = os.getenv("MODEL_TIER_ALLOWLISTS", "").strip()
    if not raw:
        return {
            "standard": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o-mini-search-preview"],
            "premium": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o", "gpt-4.1"],
            "enterprise": ["*"],
        }
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            output: dict[str, list[str]] = {}
            for key, value in parsed.items():
                if isinstance(key, str) and isinstance(value, list):
                    output[key] = [str(item) for item in value]
            return output
    except Exception:
        return {}
    return {}


def _model_allowed(requested_model: str, allowlist: list[str]) -> bool:
    if "*" in allowlist:
        return True
    return requested_model in allowlist


def enforce_tier_model(*, tenant_id: str | None, requested_model: str) -> str:
    if not tenant_id:
        return requested_model
    try:
        quota = get_tenant_quota(tenant_id)
    except Exception:
        return requested_model

    tier = str(quota.get("model_tier", "standard")).strip().lower() or "standard"
    allowlists = _parse_allowlists()
    allowlist = allowlists.get(tier, allowlists.get("standard", []))
    if _model_allowed(requested_model, allowlist):
        return requested_model
    return DEFAULT_MODEL_BY_TIER.get(tier, os.getenv("OPENAI_MODEL", "gpt-4o-mini"))

