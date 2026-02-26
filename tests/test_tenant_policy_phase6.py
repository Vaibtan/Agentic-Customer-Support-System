from __future__ import annotations

from src.services.tenant_policy import enforce_tier_model


def test_enforce_tier_model_allows_permitted_model(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.tenant_policy.get_tenant_quota",
        lambda tenant_id: {
            "tenant_id": tenant_id,
            "max_conversations_per_day": 100,
            "max_tokens_per_day": 1000,
            "model_tier": "standard",
        },
    )
    allowed = enforce_tier_model(tenant_id="tenant-1", requested_model="gpt-4o-mini")
    assert allowed == "gpt-4o-mini"


def test_enforce_tier_model_downgrades_disallowed_model(monkeypatch) -> None:
    monkeypatch.setattr(
        "src.services.tenant_policy.get_tenant_quota",
        lambda tenant_id: {
            "tenant_id": tenant_id,
            "max_conversations_per_day": 100,
            "max_tokens_per_day": 1000,
            "model_tier": "standard",
        },
    )
    downgraded = enforce_tier_model(tenant_id="tenant-1", requested_model="gpt-4o")
    assert downgraded == "gpt-4o-mini"
