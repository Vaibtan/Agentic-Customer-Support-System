from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from src.logger import get_logger
from src.services.agent_model_config import resolve_agent_model
from src.services.storage import get_active_prompt_version, upsert_prompt_version


log = get_logger(__name__)
AGENTS_CONFIG_PATH = Path("config/agents.yml")


def _iter_prompt_entries(config: dict[str, Any]) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for section_name in ("agents", "guardrail_agents"):
        section = config.get(section_name)
        if not isinstance(section, dict):
            continue
        for key, value in section.items():
            if not isinstance(value, dict):
                continue
            agent_name = value.get("name")
            prompt = value.get("prompt")
            if not isinstance(agent_name, str) or not isinstance(prompt, str):
                continue
            model = resolve_agent_model(agent_name, default_model=value.get("model"))
            entries.append((agent_name, model, prompt))
            if isinstance(key, str) and key != agent_name:
                key_model = resolve_agent_model(key, default_model=value.get("model"))
                entries.append((key, key_model, prompt))
    return entries


def bootstrap_prompt_registry_for_tenant(tenant_id: str) -> int:
    if not AGENTS_CONFIG_PATH.exists():
        return 0
    raw = AGENTS_CONFIG_PATH.read_text(encoding="utf-8")
    loaded = yaml.safe_load(raw) or {}
    config = loaded if isinstance(loaded, dict) else {}
    seeded = 0
    for agent_name, model, prompt in _iter_prompt_entries(config):
        existing = get_active_prompt_version(tenant_id=tenant_id, agent_name=agent_name)
        if existing:
            continue
        upsert_prompt_version(
            tenant_id=tenant_id,
            agent_name=agent_name,
            version=1,
            model=model,
            prompt_text=prompt,
            is_active=True,
        )
        log.info("prompt_version_seeded", tenant_id=tenant_id, agent_name=agent_name, version=1)
        seeded += 1
    return seeded


def bootstrap_prompt_registry() -> int:
    tenant_id = os.getenv("DEFAULT_TENANT_ID", "tenant_default")
    return bootstrap_prompt_registry_for_tenant(tenant_id)
