from __future__ import annotations

import argparse
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Iterable

import httpx


@dataclass(frozen=True)
class LatencySample:
    time_to_ack: float
    time_to_first_event: float
    time_to_first_answer_text: float
    time_to_complete: float


def _p95(values: Iterable[float]) -> float:
    sorted_values = sorted(values)
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    return statistics.quantiles(sorted_values, n=100, method="inclusive")[94]


def _create_conversation(client: httpx.Client, base_url: str, api_key: str) -> str:
    response = client.post(
        f"{base_url}/v1/conversations",
        json={"metadata": {"channel": "load_test"}},
        headers={"X-API-Key": api_key},
    )
    response.raise_for_status()
    return str(response.json()["id"])


def _submit_message(client: httpx.Client, base_url: str, api_key: str, conversation_id: str, content: str) -> tuple[str, float]:
    started = time.perf_counter()
    response = client.post(
        f"{base_url}/v1/conversations/{conversation_id}/messages?stream=false",
        json={"content": content},
        headers={"X-API-Key": api_key, "Idempotency-Key": f"load-{time.time_ns()}"},
    )
    response.raise_for_status()
    elapsed = time.perf_counter() - started
    run_id = str(response.json()["run_id"])
    return run_id, elapsed


def _collect_run_latencies(client: httpx.Client, base_url: str, api_key: str, conversation_id: str, run_id: str) -> tuple[float, float, float]:
    endpoint = f"{base_url}/v1/conversations/{conversation_id}/runs/{run_id}/events"
    stream_started = time.perf_counter()
    first_event_at: float | None = None
    first_answer_at: float | None = None
    done_at: float | None = None

    with client.stream("GET", endpoint, headers={"X-API-Key": api_key}) as response:
        response.raise_for_status()
        current_event = "message"
        for line in response.iter_lines():
            if not line:
                continue
            if line.startswith("event:"):
                current_event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                payload_raw = line.split(":", 1)[1].strip()
                payload = json.loads(payload_raw)
                now = time.perf_counter()
                if first_event_at is None:
                    first_event_at = now
                if current_event == "message":
                    event_payload = payload.get("payload", {})
                    text = event_payload.get("text")
                    if isinstance(text, str) and text.strip() and first_answer_at is None:
                        first_answer_at = now
                if current_event == "done":
                    done_at = now
                    break

    if first_event_at is None:
        first_event_at = time.perf_counter()
    if first_answer_at is None:
        first_answer_at = first_event_at
    if done_at is None:
        done_at = time.perf_counter()

    return (
        first_event_at - stream_started,
        first_answer_at - stream_started,
        done_at - stream_started,
    )


def _run_one(base_url: str, api_key: str, question: str) -> LatencySample:
    with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
        conversation_id = _create_conversation(client, base_url, api_key)
        run_id, time_to_ack = _submit_message(client, base_url, api_key, conversation_id, question)
        time_to_first_event, time_to_first_answer_text, time_to_complete = _collect_run_latencies(
            client, base_url, api_key, conversation_id, run_id
        )
        return LatencySample(
            time_to_ack=time_to_ack,
            time_to_first_event=time_to_first_event,
            time_to_first_answer_text=time_to_first_answer_text,
            time_to_complete=time_to_complete,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Phase 6 latency probe for SSE-based support runs")
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--api-key", default="dev-api-key")
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--question", default="How do I troubleshoot battery drain on my phone?")
    args = parser.parse_args()

    samples: list[LatencySample] = []
    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as executor:
        futures = [executor.submit(_run_one, args.base_url, args.api_key, args.question) for _ in range(args.requests)]
        for future in futures:
            samples.append(future.result())

    ack = [sample.time_to_ack for sample in samples]
    first_event = [sample.time_to_first_event for sample in samples]
    first_answer = [sample.time_to_first_answer_text for sample in samples]
    complete = [sample.time_to_complete for sample in samples]

    print("Latency summary (seconds):")
    print(f"time_to_ack p95={_p95(ack):.3f}")
    print(f"time_to_first_event p95={_p95(first_event):.3f}")
    print(f"time_to_first_answer_text p95={_p95(first_answer):.3f}")
    print(f"time_to_complete p95={_p95(complete):.3f}")


if __name__ == "__main__":
    main()

