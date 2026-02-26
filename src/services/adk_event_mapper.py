from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class MappedSSEEvent:
    event_type: str
    author: str
    payload: dict[str, Any]
    deterministic_event_id: str


def map_adk_inner_event(
    *,
    run_id: str,
    sequence: int,
    adk_event: dict[str, Any],
) -> MappedSSEEvent:
    event_kind = str(adk_event.get("kind", "message"))
    if event_kind == "tool":
        event_type = "tool_call"
        payload = {"tool_name": adk_event.get("tool_name", "unknown"), "args": adk_event.get("args", {})}
    elif event_kind == "transfer":
        event_type = "agent_transfer"
        payload = {"to_agent": adk_event.get("to_agent", "unknown")}
    elif event_kind == "error":
        event_type = "error"
        payload = {"message": str(adk_event.get("message", "unknown error"))}
    else:
        event_type = "message"
        payload = {"text": str(adk_event.get("text", ""))}

    author = str(adk_event.get("author", "system"))
    deterministic_event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{run_id}:{sequence}:{event_kind}:{author}"))
    return MappedSSEEvent(
        event_type=event_type,
        author=author,
        payload=payload,
        deterministic_event_id=deterministic_event_id,
    )

