from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.responses import Response
from fastapi.middleware.cors import CORSMiddleware

from src.api.middleware import register_correlation_middleware
from src.api.v1.routes import router as v1_router
from src.core.db import check_db_ready
from src.logger import configure_logging, get_logger
from src.observability import init_sentry, init_tracing, register_metrics_endpoint, register_metrics_middleware
from src.services.job_queue import get_redis_client
from src.services.prompt_registry import bootstrap_prompt_registry
from src.services.storage import ensure_default_tenant, initialize_phase1_schema


log = get_logger(__name__)


def _check_redis_ready() -> bool:
    try:
        client = get_redis_client()
        return bool(client.ping())
    except Exception:
        return False


def _request_body_limit_bytes() -> int:
    raw = os.getenv("MAX_REQUEST_BODY_BYTES", "1048576").strip()
    try:
        return max(1024, int(raw))
    except ValueError:
        return 1048576


def _cors_allow_origins() -> list[str]:
    raw = os.getenv("CORS_ALLOW_ORIGINS", "http://localhost:3000").strip()
    if not raw:
        return ["http://localhost:3000"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def create_app() -> FastAPI:
    configure_logging()
    init_sentry()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        initialize_phase1_schema()
        ensure_default_tenant()
        bootstrap_prompt_registry()
        log.info("api_startup_complete")
        yield

    app = FastAPI(title="Agentic Customer Support API", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_allow_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def body_size_limit_middleware(request, call_next):  # type: ignore[no-untyped-def]
        max_body_bytes = _request_body_limit_bytes()
        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > max_body_bytes:
                    return Response(
                        content='{"detail":"Request body too large"}',
                        status_code=413,
                        media_type="application/json",
                    )
            except ValueError:
                return Response(
                    content='{"detail":"Invalid Content-Length header"}',
                    status_code=400,
                    media_type="application/json",
                )
        return await call_next(request)

    register_correlation_middleware(app)
    register_metrics_middleware(app)
    register_metrics_endpoint(app)
    init_tracing(app)
    app.include_router(v1_router)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        db_ready = check_db_ready()
        redis_ready = _check_redis_ready()
        is_ready = db_ready and redis_ready

        status_code = 200 if is_ready else 503
        payload = {
            "status": "ready" if is_ready else "not_ready",
            "checks": {
                "database": db_ready,
                "redis": redis_ready,
            },
        }
        return JSONResponse(status_code=status_code, content=payload)

    return app
