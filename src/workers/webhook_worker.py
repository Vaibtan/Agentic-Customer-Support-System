from __future__ import annotations
import os
import time
from src.logger import get_logger
from src.services.webhooks import consume_webhook_jobs


log = get_logger(__name__)

def main() -> None:
    poll_interval_seconds = float(os.getenv("WEBHOOK_WORKER_POLL_SECONDS", "0.5"))
    batch_size = int(os.getenv("WEBHOOK_WORKER_BATCH_SIZE", "20"))
    log.info("webhook_worker_starting", poll_interval_seconds = poll_interval_seconds, \
        batch_size = batch_size)
    while True:
        try:
            processed = consume_webhook_jobs(max_messages = batch_size)
            if processed == 0: time.sleep(poll_interval_seconds)
        except KeyboardInterrupt: log.info("webhook_worker_stopped"); return
        except Exception as exc:
            log.warning("webhook_worker_loop_error", error = str(exc))
            time.sleep(poll_interval_seconds)

if __name__ == "__main__": main()

