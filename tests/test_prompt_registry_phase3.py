from __future__ import annotations

import pytest

from src.services.prompt_registry import bootstrap_prompt_registry_for_tenant


def test_prompt_registry_bootstrap_seeds_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    class _FakePath:
        @staticmethod
        def exists() -> bool:
            return True

        @staticmethod
        def read_text(encoding: str = "utf-8") -> str:
            return """
agents:
  support_agent:
    name: customer_support_agent
    model: gpt-4o-mini
    prompt: hello
"""

    monkeypatch.setattr("src.services.prompt_registry.AGENTS_CONFIG_PATH", _FakePath())
    monkeypatch.setattr("src.services.prompt_registry.get_active_prompt_version", lambda **_: None)

    inserted: list[dict[str, object]] = []

    def fake_upsert(**kwargs):
        inserted.append(kwargs)
        return "prompt-id"

    monkeypatch.setattr("src.services.prompt_registry.upsert_prompt_version", fake_upsert)
    seeded = bootstrap_prompt_registry_for_tenant("tenant-x")
    assert seeded >= 1
    assert inserted
    assert inserted[0]["tenant_id"] == "tenant-x"
    assert inserted[0]["agent_name"] == "customer_support_agent"
