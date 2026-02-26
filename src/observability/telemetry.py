from __future__ import annotations

import os

from fastapi import FastAPI

from src.core.db import get_engine
from src.logger import get_logger


log = get_logger(__name__)
_TRACING_BOOTSTRAPPED = False


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def init_tracing(app: FastAPI) -> None:
    global _TRACING_BOOTSTRAPPED
    if not _truthy(os.getenv("OTEL_ENABLED", "false")):
        return

    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
    except Exception as exc:
        log.warning("otel_dependency_missing", error=str(exc))
        return

    if not _TRACING_BOOTSTRAPPED:
        resource = Resource.create(
            {
                "service.name": os.getenv("OTEL_SERVICE_NAME", "agentic-customer-support-api"),
                "deployment.environment": os.getenv("OTEL_ENVIRONMENT", "local"),
            }
        )
        provider = TracerProvider(resource=resource)
        exporter = OTLPSpanExporter(
            endpoint=os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318/v1/traces"),
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)
        _TRACING_BOOTSTRAPPED = True

        try:
            SQLAlchemyInstrumentor().instrument(engine=get_engine())
        except Exception as exc:
            log.warning("otel_sqlalchemy_instrumentation_failed", error=str(exc))

    try:
        FastAPIInstrumentor.instrument_app(app)
    except Exception as exc:
        log.warning("otel_fastapi_instrumentation_failed", error=str(exc))


def current_trace_id() -> str | None:
    try:
        from opentelemetry import trace

        span = trace.get_current_span()
        context = span.get_span_context()
        if not context or not context.is_valid:
            return None
        return format(context.trace_id, "032x")
    except Exception:
        return None

