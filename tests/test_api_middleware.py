from __future__ import annotations

from uuid import UUID

from fastapi.testclient import TestClient


def test_request_id_is_generated_when_missing(raw_client: TestClient) -> None:
    response = raw_client.get("/healthz")
    assert response.status_code == 200
    request_id = response.headers.get("X-Request-ID")
    assert request_id is not None
    UUID(request_id)
    assert response.headers.get("X-Trace-ID")


def test_request_id_header_is_forwarded(raw_client: TestClient) -> None:
    response = raw_client.get("/healthz", headers={"X-Request-ID": "req-custom-001"})
    assert response.status_code == 200
    assert response.headers.get("X-Request-ID") == "req-custom-001"
    assert response.headers.get("X-Trace-ID") == "req-custom-001"


def test_request_id_present_on_error_paths(raw_client: TestClient) -> None:
    response = raw_client.post("/v1/conversations", json={"metadata": {}})
    assert response.status_code == 401
    assert response.headers.get("X-Request-ID")
    assert response.headers.get("X-Trace-ID")


def test_metrics_endpoint_exposed(raw_client: TestClient) -> None:
    response = raw_client.get("/metrics")
    assert response.status_code == 200
    assert "acs_http_requests_total" in response.text
