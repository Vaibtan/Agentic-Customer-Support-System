from __future__ import annotations

import yaml


def test_agent_config_contains_expected_team() -> None:
    with open("config/agents.yml", "r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)

    agents = config["agents"]
    assert {"support_agent", "web_agent", "sql_agent", "rag_agent"}.issubset(agents.keys())
