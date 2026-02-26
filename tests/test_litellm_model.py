from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import types as genai_types

from src.models.litellm_model import LiteLLMModel


class _AsyncChunkStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self._index = 0

    def __aiter__(self) -> "_AsyncChunkStream":
        return self

    async def __anext__(self) -> Any:
        if self._index >= len(self._chunks):
            raise StopAsyncIteration
        chunk = self._chunks[self._index]
        self._index += 1
        return chunk


def _request_from_text(text: str) -> SimpleNamespace:
    content = genai_types.Content(role="user", parts=[genai_types.Part(text=text)])
    return SimpleNamespace(contents=[content], tools_dict={})


@pytest.mark.asyncio
async def test_generate_content_async_non_stream_uses_mocked_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_acompletion(**kwargs: Any) -> Any:
        assert kwargs["model"] == "gpt-test"
        assert kwargs["stream"] is False
        assert kwargs["messages"][0]["content"] == "hello"
        message = SimpleNamespace(content="mocked answer", tool_calls=[])
        choice = SimpleNamespace(message=message)
        return SimpleNamespace(choices=[choice])

    monkeypatch.setattr("src.services.llm_gateway.litellm.acompletion", fake_acompletion)

    model = LiteLLMModel(model="gpt-test", agent_name="test_agent")
    responses = [response async for response in model.generate_content_async(_request_from_text("hello"), stream=False)]

    assert len(responses) == 1
    assert responses[0].error_message is None
    assert responses[0].content is not None
    assert responses[0].content.parts[0].text == "mocked answer"


@pytest.mark.asyncio
async def test_generate_content_async_stream_uses_mocked_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_acompletion(**kwargs: Any) -> Any:
        assert kwargs["stream"] is True
        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="part-1 "))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="part-2"))]),
        ]
        return _AsyncChunkStream(chunks)

    monkeypatch.setattr("src.services.llm_gateway.litellm.acompletion", fake_acompletion)

    model = LiteLLMModel(model="gpt-test", agent_name="test_agent")
    outputs = [response async for response in model.generate_content_async(_request_from_text("stream"), stream=True)]

    assert [item.content.parts[0].text for item in outputs] == ["part-1 ", "part-2"]
    assert all(item.partial is True for item in outputs)


@pytest.mark.asyncio
async def test_generate_content_async_returns_error_response_on_litellm_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_acompletion(**_: Any) -> Any:
        raise RuntimeError("litellm unavailable")

    monkeypatch.setattr("src.services.llm_gateway.litellm.acompletion", fake_acompletion)

    model = LiteLLMModel(model="gpt-test", agent_name="test_agent")
    responses = [response async for response in model.generate_content_async(_request_from_text("hello"), stream=False)]

    assert len(responses) == 1
    assert responses[0].content is None
    assert responses[0].error_message == "litellm unavailable"
