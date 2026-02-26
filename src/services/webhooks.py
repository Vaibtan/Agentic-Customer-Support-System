from __future__ import annotations
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any
from src.logger import get_logger
from src.services.job_queue import get_redis_client, replay_run_events, send_to_dead_letter
from src.services.resilience import call_with_resilience_sync
from src.services.storage import list_webhook_endpoints_for_dispatch, record_webhook_delivery_attempt

log = get_logger(__name__)
WEBHOOK_JOBS_STREAM = os.getenv("WEBHOOK_JOBS_STREAM", "webhook_jobs_stream")
WEBHOOK_MAX_ATTEMPTS = int(os.getenv("WEBHOOK_MAX_ATTEMPTS", "3"))
WEBHOOK_TIMEOUT_SECONDS = float(os.getenv("WEBHOOK_TIMEOUT_SECONDS", "5"))


@dataclass(frozen=True)
class WebhookDeliveryResult:
    endpoint_id: str
    success: bool
    status_code: int | None
    response_body: str | None
    error_message: str | None
    attempts: int


def enqueue_webhook_job(*, tenant_id: str, run_id: str) -> str:
    return str(get_redis_client().xadd(WEBHOOK_JOBS_STREAM, {"tenant_id": tenant_id, \
        "run_id": run_id, "created_at": time.time()}, maxlen = 10000, approximate = True))

def _sign_body(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

def _http_post(url: str, payload: dict[str, Any], secret: str) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url=url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("X-Signature-SHA256", _sign_body(secret, body))
    with urllib.request.urlopen(request, timeout=WEBHOOK_TIMEOUT_SECONDS) as response:
        status_code = int(response.status)
        response_body = response.read().decode("utf-8", errors="replace")
    return status_code, response_body


def dispatch_run_webhooks(*, tenant_id: str, run_id: str) -> list[WebhookDeliveryResult]:
    endpoints = list_webhook_endpoints_for_dispatch(tenant_id=tenant_id, active_only=True)
    events = replay_run_events(run_id=run_id, after_sequence=0)
    results: list[WebhookDeliveryResult] = []
    for endpoint in endpoints:
        endpoint_id = str(endpoint["id"])
        endpoint_url = str(endpoint["endpoint_url"])
        secret = str(endpoint["secret"])
        attempt = 0
        status_code: int | None = None
        response_body: str | None = None
        last_error: str | None = None
        success = False

        while attempt < WEBHOOK_MAX_ATTEMPTS:
            attempt += 1
            try:
                status_code, response_body = call_with_resilience_sync(
                    service_name="webhook_delivery",
                    operation_name="post",
                    fn=_http_post,
                    url=endpoint_url,
                    payload={
                        "tenant_id": tenant_id,
                        "run_id": run_id,
                        "events": [event.__dict__ for event in events],
                    },
                    secret=secret,
                )
                success = 200 <= status_code < 300
                last_error = None if success else f"non_success_status:{status_code}"
                record_webhook_delivery_attempt(
                    tenant_id=tenant_id,
                    endpoint_id=endpoint_id,
                    run_id=run_id,
                    event_id=None,
                    attempt=attempt,
                    status_code=status_code,
                    success=success,
                    response_body=response_body,
                    error_message=last_error,
                )
                if success:
                    break
            except urllib.error.HTTPError as exc:
                status_code = int(exc.code)
                response_body = exc.read().decode("utf-8", errors="replace")
                last_error = f"http_error:{exc.code}"
                record_webhook_delivery_attempt(
                    tenant_id=tenant_id,
                    endpoint_id=endpoint_id,
                    run_id=run_id,
                    event_id=None,
                    attempt=attempt,
                    status_code=status_code,
                    success=False,
                    response_body=response_body,
                    error_message=last_error,
                )
            except Exception as exc:
                last_error = str(exc)
                record_webhook_delivery_attempt(
                    tenant_id=tenant_id,
                    endpoint_id=endpoint_id,
                    run_id=run_id,
                    event_id=None,
                    attempt=attempt,
                    status_code=status_code,
                    success=False,
                    response_body=response_body,
                    error_message=last_error,
                )

        if not success:
            send_to_dead_letter(
                run_id=run_id,
                reason="webhook_delivery_failed",
                metadata={"tenant_id": tenant_id, "endpoint_id": endpoint_id, "error": last_error},
            )
        results.append(
            WebhookDeliveryResult(
                endpoint_id=endpoint_id,
                success=success,
                status_code=status_code,
                response_body=response_body,
                error_message=last_error,
                attempts=attempt,
            )
        )
    return results


def consume_webhook_jobs(*, max_messages: int = 10) -> int:
    redis_client = get_redis_client()
    entries = redis_client.xread({WEBHOOK_JOBS_STREAM: "0-0"}, count=max_messages, block=1)
    if not entries:
        return 0
    processed = 0
    for _, stream_entries in entries:
        for entry_id, fields in stream_entries:
            tenant_id = str(fields.get("tenant_id", ""))
            run_id = str(fields.get("run_id", ""))
            if tenant_id and run_id:
                dispatch_run_webhooks(tenant_id=tenant_id, run_id=run_id)
                processed += 1
            redis_client.xdel(WEBHOOK_JOBS_STREAM, entry_id)
    log.info("webhook_jobs_processed", processed=processed)
    return processed
