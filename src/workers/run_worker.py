from __future__ import annotations

import asyncio
import os
import time

from src.logger import get_logger
from src.services.job_queue import (
    ack_run_job,
    claim_stale_run_jobs,
    enqueue_run_job,
    ensure_run_jobs_group,
    publish_run_event,
    read_run_jobs,
    send_to_dead_letter,
)
from src.services.run_executor import execute_run
from src.services.run_state import STATUS_FAILED, STATUS_TIMED_OUT, is_terminal
from src.services.storage import get_latest_user_message, get_run, list_stale_queued_runs, update_run_status


log = get_logger(__name__)


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


async def _process_job(
    *,
    run_id: str,
    conversation_id: str,
    tenant_id: str,
    user_text: str,
    timeout_seconds: int,
) -> None:
    run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant_id)
    if run is None:
        send_to_dead_letter(
            run_id=run_id,
            reason="run_job_missing_db_record",
            metadata={"conversation_id": conversation_id, "tenant_id": tenant_id},
        )
        return
    if is_terminal(run.status):
        return

    effective_user_text = user_text.strip() if user_text else ""
    if not effective_user_text:
        effective_user_text = get_latest_user_message(conversation_id=conversation_id, tenant_id=tenant_id) or ""

    if not effective_user_text:
        update_run_status(run_id=run_id, next_status=STATUS_FAILED, failure_reason="missing_user_message")
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="error",
            author="system",
            payload={"message": "Missing user message payload for run execution"},
        )
        publish_run_event(
            run_id=run_id,
            conversation_id=conversation_id,
            event_type="done",
            author="system",
            payload={"reason": "failed"},
        )
        return

    try:
        await asyncio.wait_for(
            execute_run(
                run_id=run_id,
                conversation_id=conversation_id,
                tenant_id=tenant_id,
                user_text=effective_user_text,
            ),
            timeout=float(timeout_seconds),
        )
    except asyncio.TimeoutError:
        latest_run = get_run(run_id=run_id, conversation_id=conversation_id, tenant_id=tenant_id)
        if latest_run and not is_terminal(latest_run.status):
            update_run_status(
                run_id=run_id,
                next_status=STATUS_TIMED_OUT,
                failure_reason=f"run execution timed out after {timeout_seconds}s",
            )
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="error",
                author="system",
                payload={"message": "Run execution timeout"},
            )
            publish_run_event(
                run_id=run_id,
                conversation_id=conversation_id,
                event_type="done",
                author="system",
                payload={"reason": "timed_out"},
            )
        send_to_dead_letter(
            run_id=run_id,
            reason="run_execution_timeout",
            metadata={"conversation_id": conversation_id, "tenant_id": tenant_id},
        )


def _recover_stale_queued_runs() -> int:
    stale_after_seconds = _int_env("RUN_STALE_QUEUED_SECONDS", 45)
    recover_limit = _int_env("RUN_STALE_RECOVERY_LIMIT", 100)
    redis_client = None
    recovered = 0
    for run in list_stale_queued_runs(older_than_seconds=stale_after_seconds, limit=recover_limit):
        if redis_client is None:
            from src.services.job_queue import get_redis_client

            redis_client = get_redis_client()
        lock_key = f"run_requeue_lock:{run.run_id}"
        locked = redis_client.set(lock_key, "1", nx=True, ex=max(30, stale_after_seconds))
        if not locked:
            continue
        user_text = get_latest_user_message(conversation_id=run.conversation_id, tenant_id=run.tenant_id) or ""
        enqueue_run_job(
            run_id=run.run_id,
            conversation_id=run.conversation_id,
            tenant_id=run.tenant_id,
            user_text=user_text,
        )
        recovered += 1
    return recovered


async def _run_loop() -> None:
    ensure_run_jobs_group()
    consumer_name = os.getenv("RUN_JOBS_CONSUMER", f"run-worker-{os.getpid()}")
    poll_ms = _int_env("RUN_WORKER_POLL_MS", 1000)
    batch_size = _int_env("RUN_WORKER_BATCH_SIZE", 10)
    timeout_seconds = _int_env("RUN_EXECUTION_TIMEOUT_SECONDS", 180)
    claim_idle_ms = _int_env("RUN_WORKER_CLAIM_IDLE_MS", 30000)
    recovery_interval_seconds = _int_env("RUN_RECOVERY_INTERVAL_SECONDS", 15)
    next_recovery = time.monotonic()

    log.info(
        "run_worker_starting",
        consumer_name=consumer_name,
        poll_ms=poll_ms,
        batch_size=batch_size,
        timeout_seconds=timeout_seconds,
    )

    while True:
        now = time.monotonic()
        if now >= next_recovery:
            try:
                recovered = _recover_stale_queued_runs()
                if recovered:
                    log.info("run_worker_recovered_stale_runs", recovered=recovered)
            except Exception as exc:
                log.warning("run_worker_recovery_failed", error=str(exc))
            next_recovery = now + float(recovery_interval_seconds)

        try:
            claimed = claim_stale_run_jobs(
                consumer_name=consumer_name,
                min_idle_ms=claim_idle_ms,
                count=batch_size,
            )
            fresh = read_run_jobs(
                consumer_name=consumer_name,
                count=batch_size,
                block_ms=poll_ms,
            )
            jobs = claimed + fresh
            if not jobs:
                await asyncio.sleep(0.05)
                continue

            for job in jobs:
                if not job.run_id or not job.conversation_id or not job.tenant_id:
                    send_to_dead_letter(
                        run_id=job.run_id or "unknown",
                        reason="invalid_run_job_payload",
                        metadata={
                            "stream_id": job.stream_id,
                            "conversation_id": job.conversation_id,
                            "tenant_id": job.tenant_id,
                        },
                    )
                    ack_run_job(stream_id=job.stream_id)
                    continue

                try:
                    await _process_job(
                        run_id=job.run_id,
                        conversation_id=job.conversation_id,
                        tenant_id=job.tenant_id,
                        user_text=job.user_text,
                        timeout_seconds=timeout_seconds,
                    )
                finally:
                    ack_run_job(stream_id=job.stream_id)
        except KeyboardInterrupt:
            log.info("run_worker_stopped")
            return
        except Exception as exc:
            log.warning("run_worker_loop_error", error=str(exc))
            await asyncio.sleep(0.5)


def main() -> None:
    asyncio.run(_run_loop())


if __name__ == "__main__":
    main()
