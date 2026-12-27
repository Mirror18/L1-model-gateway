"""Anthropic 协议互转与客户端工厂测试（不发起真实网络请求）。"""
from __future__ import annotations

import json

import httpx
import pytest

from gateway.backends.anthropic import (
    AnthropicClient,
    from_anthropic_response,
    to_anthropic_payload,
)
from gateway.config import BackendConfig
from gateway.core.router import Router
from gateway.store.postgres import BackendRecord


def test_to_anthropic_payload_converts_system_tools_and_messages():
    payload = {
        "model": "claude-3-5-sonnet-20241022",
        "messages": [
            {"role": "system", "content": "be brief"},
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "calc.add", "arguments": "{\"a\": 1, \"b\": 2}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "3"},
        ],
        "max_tokens": 64,
        "temperature": 0.2,
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "calc.add",
                    "description": "add",
                    "parameters": {"type": "object", "properties": {"a": {"type": "number"}}},
                },
            }
        ],
        "tool_choice": "auto",
    }
    body = to_anthropic_payload(payload)
    assert body["system"] == "be brief"
    assert body["max_tokens"] == 64
    assert body["messages"][0] == {"role": "user", "content": [{"type": "text", "text": "hi"}]}
    assert body["messages"][1]["content"][0]["type"] == "tool_use"
    assert body["messages"][1]["content"][0]["input"] == {"a": 1, "b": 2}
    assert body["messages"][2]["content"][0]["type"] == "tool_result"
    assert body["tools"][0]["name"] == "calc.add"
    assert body["tool_choice"] == {"type": "auto"}


def test_from_anthropic_response_maps_text_tools_and_usage():
    data = {
        "id": "msg_1",
        "model": "claude-3-5-sonnet-20241022",
        "content": [
            {"type": "text", "text": "hello"},
            {"type": "tool_use", "id": "toolu_1", "name": "calc.add", "input": {"a": 1}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 4},
    }
    out = from_anthropic_response(data, requested_model="claude")
    choice = out["choices"][0]
    assert choice["message"]["content"] == "hello"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "calc.add"
    assert json.loads(choice["message"]["tool_calls"][0]["function"]["arguments"]) == {"a": 1}
    assert choice["finish_reason"] == "tool_calls"
    assert out["usage"] == {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14}


@pytest.mark.asyncio
async def test_anthropic_client_non_stream_with_mock_transport():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "k-test"
        assert request.url.path == "/v1/messages"
        return httpx.Response(
            200,
            json={
                "id": "msg_ok",
                "model": "claude-3-5-haiku-20241022",
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 5, "output_tokens": 2},
            },
        )

    client = AnthropicClient(
        "anthropic",
        "https://api.anthropic.com",
        api_key="k-test",
        transport=httpx.MockTransport(handler),
    )
    try:
        resp = await client.chat_completion(
            {"model": "claude-3-5-haiku-20241022", "messages": [{"role": "user", "content": "hi"}]}
        )
        assert resp["choices"][0]["message"]["content"] == "ok"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_anthropic_client_stream_translates_to_openai_sse():
    events = [
        {"type": "message_start", "message": {"id": "msg_s", "model": "claude", "usage": {"input_tokens": 3}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "he"}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "llo"}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}},
        {"type": "message_stop"},
    ]
    sse_body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_body)

    client = AnthropicClient(
        "anthropic",
        "https://api.anthropic.com",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )
    try:
        out = [
            chunk
            async for chunk in client.chat_completion_stream(
                {
                    "model": "claude",
                    "messages": [{"role": "user", "content": "hi"}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
            )
        ]
    finally:
        await client.aclose()
    text_chunks = [c for c in out if "content" in c and "he" in c or "llo" in c]
    assert any('"he"' in c for c in text_chunks) and any('"llo"' in c for c in text_chunks)
    assert out[-1].strip() == "data: [DONE]"
    assert any('"finish_reason": "stop"' in c for c in out)
    assert any('"prompt_tokens": 3' in c for c in out)


def test_router_default_client_factory_picks_anthropic():
    record = BackendRecord(
        name="a", type="anthropic", base_url="https://api.anthropic.com",
        models=["claude-3-5-haiku-20241022"],
    )
    client = Router._default_client(record)
    assert isinstance(client, AnthropicClient)
    backend_cfg = BackendConfig(name="o", type="openai_compat", base_url="https://x/v1", models=["m"])
    assert not isinstance(Router._default_client(BackendRecord.from_config(backend_cfg)), AnthropicClient)
