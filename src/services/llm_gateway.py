from __future__ import annotations

import os
from functools import lru_cache
from typing import Any

import litellm

from src.core.runtime_context import get_current_tenant_id
from src.observability import current_trace_id
from src.services.resilience import call_with_resilience_async
from src.services.tenant_policy import enforce_tier_model


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


@lru_cache(maxsize=1)
def _configure_callbacks_once() -> None:
    if _truthy(os.getenv("ENABLE_LANGFUSE", "false")):
        callbacks = list(getattr(litellm, "success_callback", []) or [])
        if "langfuse" not in callbacks:
            callbacks.append("langfuse")
        litellm.success_callback = callbacks

        failure_callbacks = list(getattr(litellm, "failure_callback", []) or [])
        if "langfuse" not in failure_callbacks:
            failure_callbacks.append("langfuse")
        litellm.failure_callback = failure_callbacks


def _base_completion_kwargs(*, model: str, stream: bool) -> dict[str, Any]:
    kwargs: dict[str, Any] = {"model": model, "stream": stream}
    proxy_url = os.getenv("LITELLM_PROXY_URL", "").strip()
    if proxy_url:
        kwargs["api_base"] = proxy_url.rstrip("/")
        proxy_key = os.getenv("LITELLM_PROXY_API_KEY", "").strip()
        if proxy_key:
            kwargs["api_key"] = proxy_key

    trace_id = current_trace_id()
    if trace_id:
        kwargs["extra_headers"] = {"x-trace-id": trace_id}
    return kwargs


async def acompletion(
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    stream: bool,
    metadata: dict[str, Any] | None = None,
) -> Any:
    _configure_callbacks_once()
    tenant_id = get_current_tenant_id()
    effective_model = enforce_tier_model(tenant_id=tenant_id, requested_model=model)
    kwargs = _base_completion_kwargs(model=effective_model, stream=stream)
    kwargs["messages"] = messages
    if tools is not None:
        kwargs["tools"] = tools
    effective_metadata = dict(metadata or {})
    effective_metadata["requested_model"] = model
    effective_metadata["effective_model"] = effective_model
    if tenant_id:
        effective_metadata["tenant_id"] = tenant_id
    kwargs["metadata"] = effective_metadata

    return await call_with_resilience_async(
        service_name="llm",
        operation_name="acompletion",
        fn=litellm.acompletion,
        **kwargs,
    )
