from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any
from uuid import uuid4

from redis import Redis

from src.observability import record_run_event


RUN_JOBS_STREAM = os.getenv("RUN_JOBS_STREAM", "run_jobs_stream")
RUN_JOBS_GROUP = os.getenv("RUN_JOBS_GROUP", "run_jobs_group")
RUN_EVENTS_STREAM_PREFIX = os.getenv("RUN_EVENTS_STREAM_PREFIX", "run_events")
DEAD_LETTER_STREAM = os.getenv("DEAD_LETTER_STREAM", "dead_letter_stream")


@dataclass(frozen=True)
class EventEnvelope:
    sse_id: str
    event_id: str
    sequence: int
    conversation_id: str
    run_id: str
    timestamp: str
    author: str
    type: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class RunJob:
    stream_id: str
    run_id: str
    conversation_id: str
    tenant_id: str
    user_text: str
    enqueued_at: str


def _utcnow_iso() -> str:
    return datetime.now(tz=UTC).isoformat()


@lru_cache(maxsize=1)
def get_redis_client() -> Redis:
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    return Redis.from_url(redis_url, decode_responses=True)


def _events_stream_key(run_id: str) -> str:
    return f"{RUN_EVENTS_STREAM_PREFIX}:{run_id}"


def _run_sequence_key(run_id: str) -> str:
    return f"run_seq:{run_id}"


def ensure_run_jobs_group() -> None:
    redis_client = get_redis_client()
    try:
        redis_client.xgroup_create(
            RUN_JOBS_STREAM,
            RUN_JOBS_GROUP,
            id="0-0",
            mkstream=True,
        )
    except Exception as exc:
        if "BUSYGROUP" not in str(exc):
            raise


def enqueue_run_job(*, run_id: str, conversation_id: str, tenant_id: str, user_text: str | None = None) -> str:
    redis_client = get_redis_client()
    return str(
        redis_client.xadd(
            RUN_JOBS_STREAM,
            {
                "run_id": run_id,
                "conversation_id": conversation_id,
                "tenant_id": tenant_id,
                "user_text": user_text or "",
                "enqueued_at": _utcnow_iso(),
            },
            maxlen=10000,
            approximate=True,
        )
    )


def read_run_jobs(*, consumer_name: str, count: int = 10, block_ms: int = 1000) -> list[RunJob]:
    ensure_run_jobs_group()
    redis_client = get_redis_client()
    streams = redis_client.xreadgroup(
        RUN_JOBS_GROUP,
        consumer_name,
        streams={RUN_JOBS_STREAM: ">"},
        count=count,
        block=block_ms,
    )
    return _parse_run_jobs(streams)


def claim_stale_run_jobs(*, consumer_name: str, min_idle_ms: int, count: int = 10) -> list[RunJob]:
    ensure_run_jobs_group()
    redis_client = get_redis_client()
    try:
        claim_result = redis_client.xautoclaim(
            RUN_JOBS_STREAM,
            RUN_JOBS_GROUP,
            consumer_name,
            min_idle_time=min_idle_ms,
            start_id="0-0",
            count=count,
        )
    except Exception:
        return []
    if not claim_result or len(claim_result) < 2:
        return []
    entries = claim_result[1]
    if not entries:
        return []
    return [
        _to_run_job(stream_id=entry_id, fields=fields)
        for entry_id, fields in entries
    ]


def ack_run_job(*, stream_id: str) -> None:
    redis_client = get_redis_client()
    redis_client.xack(RUN_JOBS_STREAM, RUN_JOBS_GROUP, stream_id)
    redis_client.xdel(RUN_JOBS_STREAM, stream_id)


def publish_run_event(
    *,
    run_id: str,
    conversation_id: str,
    event_type: str,
    author: str,
    payload: dict[str, Any],
    event_id: str | None = None,
) -> EventEnvelope:
    redis_client = get_redis_client()
    sequence = int(redis_client.incr(_run_sequence_key(run_id)))
    effective_event_id = event_id or str(uuid4())
    timestamp = _utcnow_iso()
    sse_id = f"{run_id}:{sequence}"

    stream_payload = {
        "sse_id": sse_id,
        "event_id": effective_event_id,
        "sequence": sequence,
        "conversation_id": conversation_id,
        "run_id": run_id,
        "timestamp": timestamp,
        "author": author,
        "type": event_type,
        "payload": json.dumps(payload),
    }
    redis_client.xadd(
        _events_stream_key(run_id),
        stream_payload,
        maxlen=int(os.getenv("RUN_EVENTS_MAXLEN", "2000")),
        approximate=True,
    )
    record_run_event(event_type=event_type, author=author)
    return EventEnvelope(
        sse_id=sse_id,
        event_id=effective_event_id,
        sequence=sequence,
        conversation_id=conversation_id,
        run_id=run_id,
        timestamp=timestamp,
        author=author,
        type=event_type,
        payload=payload,
    )


def replay_run_events(*, run_id: str, after_sequence: int) -> list[EventEnvelope]:
    redis_client = get_redis_client()
    raw_events = redis_client.xrange(_events_stream_key(run_id), min="-", max="+")
    envelopes: list[EventEnvelope] = []
    for _, fields in raw_events:
        sequence = int(fields.get("sequence", 0))
        if sequence <= after_sequence:
            continue
        envelopes.append(_to_envelope(fields))
    return envelopes


def read_new_events(*, run_id: str, last_stream_id: str, block_ms: int = 1000) -> tuple[list[EventEnvelope], str]:
    redis_client = get_redis_client()
    stream_key = _events_stream_key(run_id)
    streams = redis_client.xread({stream_key: last_stream_id}, count=100, block=block_ms)
    if not streams:
        return [], last_stream_id

    _, entries = streams[0]
    envelopes: list[EventEnvelope] = []
    latest_stream_id = last_stream_id
    for entry_id, fields in entries:
        envelopes.append(_to_envelope(fields))
        latest_stream_id = entry_id
    return envelopes, latest_stream_id


def queue_depth() -> int:
    return int(get_redis_client().xlen(RUN_JOBS_STREAM))


def send_to_dead_letter(*, run_id: str, reason: str, metadata: dict[str, Any] | None = None) -> None:
    get_redis_client().xadd(
        DEAD_LETTER_STREAM,
        {
            "run_id": run_id,
            "reason": reason,
            "metadata": json.dumps(metadata or {}),
            "timestamp": _utcnow_iso(),
        },
        maxlen=5000,
        approximate=True,
    )


def _to_envelope(fields: dict[str, Any]) -> EventEnvelope:
    payload_raw = fields.get("payload", "{}")
    payload = payload_raw if isinstance(payload_raw, dict) else json.loads(payload_raw)
    return EventEnvelope(
        sse_id=str(fields["sse_id"]),
        event_id=str(fields["event_id"]),
        sequence=int(fields["sequence"]),
        conversation_id=str(fields["conversation_id"]),
        run_id=str(fields["run_id"]),
        timestamp=str(fields["timestamp"]),
        author=str(fields["author"]),
        type=str(fields["type"]),
        payload=payload,
    )


def _parse_run_jobs(streams: list[Any]) -> list[RunJob]:
    if not streams:
        return []
    output: list[RunJob] = []
    for _, entries in streams:
        for entry_id, fields in entries:
            output.append(_to_run_job(stream_id=entry_id, fields=fields))
    return output


def _to_run_job(*, stream_id: str, fields: dict[str, Any]) -> RunJob:
    return RunJob(
        stream_id=stream_id,
        run_id=str(fields.get("run_id", "")),
        conversation_id=str(fields.get("conversation_id", "")),
        tenant_id=str(fields.get("tenant_id", "")),
        user_text=str(fields.get("user_text", "")),
        enqueued_at=str(fields.get("enqueued_at", "")),
    )
