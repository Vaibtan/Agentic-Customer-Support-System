from __future__ import annotations

import json
import os
import base64
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from src.services.resilience import call_with_resilience_sync


@dataclass(frozen=True)
class ConnectorResult:
    ok: bool
    status_code: int | None
    response_body: str | None
    error_message: str | None


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout_seconds: float) -> tuple[int, str]:
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url=url, data=body, method="POST")
    for key, value in headers.items():
        request.add_header(key, value)
    request.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return int(response.status), response.read().decode("utf-8", errors="replace")


def send_to_zendesk(*, subject: str, comment: str, external_id: str) -> ConnectorResult:
    base_url = os.getenv("ZENDESK_BASE_URL", "").rstrip("/")
    email = os.getenv("ZENDESK_EMAIL", "")
    token = os.getenv("ZENDESK_API_TOKEN", "")
    if not base_url or not email or not token:
        return ConnectorResult(ok=False, status_code=None, response_body=None, error_message="Zendesk env not configured")

    auth_header = base64.b64encode(f"{email}/token:{token}".encode("utf-8")).decode("utf-8")
    payload = {
        "ticket": {
            "subject": subject,
            "comment": {"body": comment},
            "external_id": external_id,
        }
    }
    try:
        status_code, body = call_with_resilience_sync(
            service_name="zendesk",
            operation_name="create_ticket",
            fn=_post_json,
            url=f"{base_url}/api/v2/tickets.json",
            payload=payload,
            headers={"Authorization": f"Basic {auth_header}"},
            timeout_seconds=float(os.getenv("CONNECTOR_TIMEOUT_SECONDS", "8")),
        )
        return ConnectorResult(ok=200 <= status_code < 300, status_code=status_code, response_body=body, error_message=None)
    except urllib.error.HTTPError as exc:
        return ConnectorResult(
            ok=False,
            status_code=int(exc.code),
            response_body=exc.read().decode("utf-8", errors="replace"),
            error_message=f"http_error:{exc.code}",
        )
    except Exception as exc:
        return ConnectorResult(ok=False, status_code=None, response_body=None, error_message=str(exc))


def send_to_slack(*, channel: str, text: str) -> ConnectorResult:
    webhook_url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return ConnectorResult(ok=False, status_code=None, response_body=None, error_message="Slack webhook env not configured")
    payload = {"channel": channel, "text": text}
    try:
        status_code, body = call_with_resilience_sync(
            service_name="slack",
            operation_name="post_message",
            fn=_post_json,
            url=webhook_url,
            payload=payload,
            headers={},
            timeout_seconds=float(os.getenv("CONNECTOR_TIMEOUT_SECONDS", "8")),
        )
        return ConnectorResult(ok=200 <= status_code < 300, status_code=status_code, response_body=body, error_message=None)
    except urllib.error.HTTPError as exc:
        return ConnectorResult(
            ok=False,
            status_code=int(exc.code),
            response_body=exc.read().decode("utf-8", errors="replace"),
            error_message=f"http_error:{exc.code}",
        )
    except Exception as exc:
        return ConnectorResult(ok=False, status_code=None, response_body=None, error_message=str(exc))
