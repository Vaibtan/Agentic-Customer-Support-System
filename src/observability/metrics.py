from __future__ import annotations

import time
from typing import Any

from fastapi import FastAPI, Request, Response

from src.logger import get_logger


log = get_logger(__name__)

try:
    from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

    _PROMETHEUS_AVAILABLE = True
except Exception:
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"
    _PROMETHEUS_AVAILABLE = False

    class _NoopMetric:
        def labels(self, **_: Any) -> "_NoopMetric":
            return self

        def inc(self, amount: float = 1.0) -> None:
            return None

        def observe(self, value: float) -> None:
            return None

    def generate_latest() -> bytes:  # type: ignore[override]
        return b"# prometheus_client not installed\n"

    def Counter(*_: Any, **__: Any) -> _NoopMetric:  # type: ignore[misc]
        return _NoopMetric()

    def Histogram(*_: Any, **__: Any) -> _NoopMetric:  # type: ignore[misc]
        return _NoopMetric()


HTTP_REQUESTS_TOTAL = Counter(
    "acs_http_requests_total",
    "Total HTTP requests",
    labelnames=("method", "path", "status"),
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "acs_http_request_duration_seconds",
    "HTTP request duration in seconds",
    labelnames=("method", "path"),
)
RUN_EVENTS_TOTAL = Counter(
    "acs_run_events_total",
    "SSE events published per run",
    labelnames=("event_type", "author"),
)
RUN_EXECUTION_DURATION_SECONDS = Histogram(
    "acs_run_execution_duration_seconds",
    "Run execution duration in seconds",
    labelnames=("status",),
)
TOOL_CALL_DURATION_SECONDS = Histogram(
    "acs_tool_call_duration_seconds",
    "Tool call duration in seconds",
    labelnames=("agent_name", "tool_name"),
)
RAG_STAGE_DURATION_SECONDS = Histogram(
    "acs_rag_stage_duration_seconds",
    "RAG stage duration in seconds",
    labelnames=("stage", "strategy"),
)
RAG_STAGE_COST_USD = Counter(
    "acs_rag_stage_cost_usd_total",
    "Estimated RAG stage cost in USD",
    labelnames=("stage",),
)
RAG_ITERATIONS_TOTAL = Counter(
    "acs_rag_iterations_total",
    "Total RAG retrieval iterations",
    labelnames=("status",),
)


def register_metrics_middleware(app: FastAPI) -> None:
    @app.middleware("http")
    async def metrics_middleware(request: Request, call_next) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        elapsed = time.perf_counter() - start

        path = request.url.path
        method = request.method
        status_code = str(response.status_code)
        HTTP_REQUESTS_TOTAL.labels(method=method, path=path, status=status_code).inc()
        HTTP_REQUEST_DURATION_SECONDS.labels(method=method, path=path).observe(elapsed)
        return response


def register_metrics_endpoint(app: FastAPI) -> None:
    @app.get("/metrics")
    def metrics() -> Response:
        payload = generate_latest()
        return Response(content=payload, media_type=CONTENT_TYPE_LATEST)

    if not _PROMETHEUS_AVAILABLE:
        log.warning("prometheus_client_unavailable")


def record_run_event(event_type: str, author: str) -> None:
    RUN_EVENTS_TOTAL.labels(event_type=event_type, author=author).inc()


def observe_run_execution_duration(*, status: str, duration_seconds: float) -> None:
    RUN_EXECUTION_DURATION_SECONDS.labels(status=status).observe(duration_seconds)


def observe_tool_call_duration(*, agent_name: str, tool_name: str, duration_seconds: float) -> None:
    TOOL_CALL_DURATION_SECONDS.labels(agent_name=agent_name, tool_name=tool_name).observe(duration_seconds)


def observe_rag_stage_duration(*, stage: str, strategy: str, duration_seconds: float) -> None:
    RAG_STAGE_DURATION_SECONDS.labels(stage=stage, strategy=strategy).observe(duration_seconds)


def add_rag_stage_cost(*, stage: str, cost_usd: float) -> None:
    if cost_usd <= 0:
        return
    RAG_STAGE_COST_USD.labels(stage=stage).inc(cost_usd)


def increment_rag_iterations(*, status: str, count: int = 1) -> None:
    RAG_ITERATIONS_TOTAL.labels(status=status).inc(count)
