"""OpenAICompatClient 协议层测试（httpx.MockTransport，无真实网络）。"""
from __future__ import annotations

import json

import httpx
import pytest

from gateway.backends.base import BackendError, is_retryable_status
from gateway.backends.openai_compat import OpenAICompatClient


def _client(handler):
    transport = httpx.MockTransport(handler)
    return OpenAICompatClient(
        name="stub", base_url="http://stub.local/v1", api_key="k-1", transport=transport
    )


@pytest.mark.asyncio
async def test_chat_completion_success_and_headers():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"id": "x", "choices": [], "usage": {"prompt_tokens": 1}})

    client = _client(handler)
    data = await client.chat_completion({"model": "m", "messages": []})
    assert data["id"] == "x"
    assert seen["url"] == "http://stub.local/v1/chat/completions"
    assert seen["auth"] == "Bearer k-1"
    assert seen["body"]["model"] == "m"
    await client.aclose()


@pytest.mark.asyncio
async def test_chat_completion_forwards_x_trace_id():
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["trace"] = request.headers.get("x-trace-id")
        return httpx.Response(200, json={"id": "x", "choices": []})

    client = _client(handler)
    await client.chat_completion({"model": "m", "messages": []}, trace_id="tr_0123456789abcdef")
    assert seen["trace"] == "tr_0123456789abcdef"
    await client.aclose()


@pytest.mark.asyncio
async def test_stream_forwards_x_trace_id():
    seen: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["trace"] = request.headers.get("x-trace-id")
        return httpx.Response(200, content=b'data: {"choices":[{"delta":{"content":"a"}}]}\n\n')

    client = _client(handler)
    _ = [ev async for ev in client.chat_completion_stream(
        {"model": "m", "stream": True}, trace_id="tr_stream_trace"
    )]
    assert seen["trace"] == "tr_stream_trace"
    await client.aclose()


@pytest.mark.asyncio
async def test_error_status_maps_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": {"message": "overloaded"}})

    client = _client(handler)
    with pytest.raises(BackendError) as ei:
        await client.chat_completion({"model": "m", "messages": []})
    err = ei.value
    assert err.status_code == 503 and err.retryable is True
    assert "overloaded" in err.message
    await client.aclose()


@pytest.mark.asyncio
async def test_400_is_not_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": {"message": "bad", "type": "invalid_request_error"}})

    client = _client(handler)
    with pytest.raises(BackendError) as ei:
        await client.chat_completion({"model": "m", "messages": []})
    assert ei.value.status_code == 400 and ei.value.retryable is False
    assert ei.value.body["error"]["message"] == "bad"
    await client.aclose()


@pytest.mark.asyncio
async def test_connect_error_is_retryable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = _client(handler)
    with pytest.raises(BackendError) as ei:
        await client.chat_completion({"model": "m", "messages": []})
    assert ei.value.kind == "connect" and ei.value.retryable is True
    await client.aclose()


@pytest.mark.asyncio
async def test_stream_splits_events_and_checks_status_before_yield():
    sse = (
        'data: {"choices":[{"delta":{"content":"a"}}]}\n\n'
        'data: {"choices":[],"usage":{"prompt_tokens":2,"completion_tokens":3}}\n\n'
        "data: [DONE]\n\n"
    ).encode()
    # 故意按任意字节切块，验证网关事件级重组
    chunks = [sse[i : i + 7] for i in range(0, len(sse), 7)]

    class ChunkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            for c in chunks:
                yield c

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=ChunkStream()
        )

    client = _client(handler)
    events = [ev async for ev in client.chat_completion_stream({"model": "m", "stream": True})]
    assert len(events) == 3
    assert events[0].endswith("\n\n")
    usage = json.loads(events[1].removeprefix("data: "))["usage"]
    assert usage["prompt_tokens"] == 2 and usage["completion_tokens"] == 3
    assert events[2] == "data: [DONE]\n\n"
    await client.aclose()


@pytest.mark.asyncio
async def test_stream_error_status_raises_before_first_yield():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"error": {"message": "bad gateway"}})

    client = _client(handler)
    got = []
    with pytest.raises(BackendError) as ei:
        async for ev in client.chat_completion_stream({"model": "m", "stream": True}):
            got.append(ev)
    assert got == []
    assert ei.value.status_code == 502 and ei.value.retryable is True
    await client.aclose()


@pytest.mark.asyncio
async def test_list_models_parses_ids():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"object": "list", "data": [{"id": "m1"}, {"id": "m2"}]})

    client = _client(handler)
    assert await client.list_models() == ["m1", "m2"]
    await client.aclose()


def test_retryable_status_table():
    assert is_retryable_status(429)
    assert is_retryable_status(500) and is_retryable_status(503)
    assert is_retryable_status(401) and is_retryable_status(403)
    assert is_retryable_status(408)
    assert not is_retryable_status(400)
    assert not is_retryable_status(404)
    assert not is_retryable_status(422)
