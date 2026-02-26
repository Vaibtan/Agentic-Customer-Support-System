from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


AGENTS_CONFIG_PATH = Path("config/agents.yml")


def _read_config() -> dict[str, Any]:
    if not AGENTS_CONFIG_PATH.exists():
        return {}
    raw = AGENTS_CONFIG_PATH.read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw) or {}
    return loaded if isinstance(loaded, dict) else {}


def _collect_models(section: dict[str, Any]) -> dict[str, str]:
    output: dict[str, str] = {}
    for key, value in section.items():
        if not isinstance(value, dict):
            continue
        model = value.get("model")
        if not isinstance(model, str) or not model.strip():
            continue
        model_name = model.strip()
        output[key] = model_name
        agent_name = value.get("name")
        if isinstance(agent_name, str) and agent_name.strip():
            output[agent_name.strip()] = model_name
    return output


def _parse_overrides() -> dict[str, str]:
    raw = os.getenv("AGENT_MODEL_OVERRIDES", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    output: dict[str, str] = {}
    for key, value in parsed.items():
        if isinstance(key, str) and isinstance(value, str) and value.strip():
            output[key] = value.strip()
    return output


@lru_cache(maxsize=1)
def get_agent_model_map() -> dict[str, str]:
    config = _read_config()
    models: dict[str, str] = {}
    for section_name in ("agents", "guardrail_agents"):
        section = config.get(section_name)
        if isinstance(section, dict):
            models.update(_collect_models(section))
    models.update(_parse_overrides())
    return models


def clear_agent_model_cache() -> None:
    get_agent_model_map.cache_clear()


def resolve_agent_model(agent_name: str, *, default_model: str | None = None) -> str:
    models = get_agent_model_map()
    configured = models.get(agent_name)
    if configured:
        return configured
    if default_model:
        return default_model
    return os.getenv("OPENAI_MODEL", "gpt-4o-mini")

