from __future__ import annotations

import json

import pytest

from src.services.agent_model_config import clear_agent_model_cache, get_agent_model_map, resolve_agent_model


def test_agent_model_map_contains_named_agents() -> None:
    clear_agent_model_cache()
    model_map = get_agent_model_map()
    assert model_map["customer_support_agent"] == "gpt-4o-mini"
    assert model_map["database_agent"] == "gpt-4o"
    assert model_map["knowledge_base_agent"] == "gpt-4o"


def test_agent_model_overrides_take_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_MODEL_OVERRIDES", json.dumps({"database_agent": "gpt-4o-mini"}))
    clear_agent_model_cache()
    assert resolve_agent_model("database_agent", default_model="gpt-4o") == "gpt-4o-mini"
