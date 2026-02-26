from __future__ import annotations

from typing import Any

import pytest

from src.services.llm_gateway import acompletion


@pytest.mark.asyncio
async def test_llm_gateway_uses_proxy_and_trace_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LITELLM_PROXY_URL", "http://litellm-proxy:4000")
    monkeypatch.setenv("LITELLM_PROXY_API_KEY", "proxy-key")
    monkeypatch.setattr("src.services.llm_gateway.current_trace_id", lambda: "trace-123")

    captured: dict[str, Any] = {}

    async def fake_call_with_resilience_async(*, fn: Any, service_name: str, operation_name: str, **kwargs: Any) -> Any:
        captured["service_name"] = service_name
        captured["operation_name"] = operation_name
        captured["kwargs"] = kwargs
        return {"ok": True}

    monkeypatch.setattr("src.services.llm_gateway.call_with_resilience_async", fake_call_with_resilience_async)

    result = await acompletion(
        model="gpt-4o-mini",
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        stream=False,
        metadata={"agent_name": "customer_support_agent"},
    )

    assert result == {"ok": True}
    kwargs = captured["kwargs"]
    assert kwargs["api_base"] == "http://litellm-proxy:4000"
    assert kwargs["api_key"] == "proxy-key"
    assert kwargs["extra_headers"]["x-trace-id"] == "trace-123"
