from __future__ import annotations

import re
from typing import Awaitable, Callable
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from structlog.contextvars import bind_contextvars, clear_contextvars

from src.core.runtime_context import reset_current_tenant_id
from src.logger import logger


def register_correlation_middleware(app: FastAPI) -> None:
    request_id_pattern = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

    @app.middleware("http")
    async def correlation_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        raw_request_id = request.headers.get("X-Request-ID", "")
        request_id = raw_request_id if request_id_pattern.fullmatch(raw_request_id) else str(uuid4())
        trace_id = request_id
        clear_contextvars()
        bind_contextvars(
            request_id=request_id,
            trace_id=trace_id,
            method=request.method,
            path=request.url.path,
        )
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("request_failed")
            tenant_token = getattr(request.state, "tenant_context_token", None)
            if tenant_token is not None:
                reset_current_tenant_id(tenant_token)
            clear_contextvars()
            raise
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Trace-ID"] = trace_id
        tenant_token = getattr(request.state, "tenant_context_token", None)
        if tenant_token is not None:
            reset_current_tenant_id(tenant_token)
        clear_contextvars()
        return response
