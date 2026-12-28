"""Anthropic Messages API 后端客户端：请求/响应在网关内部与 OpenAI 协议互转。"""
from __future__ import annotations

import json
import time
from typing import Any, AsyncIterator

import httpx

from gateway.backends.base import BackendError

_ANTHROPIC_VERSION = "2023-06-01"

_STOP_REASON_MAP = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "tool_use": "tool_calls",
    "pause_turn": "stop",
    "refusal": "content_filter",
}


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "".join(parts)
    return str(content)


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(str(raw))
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _safe_json(resp: httpx.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return None


def _error_message(body: Any, status_code: int) -> str:
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
    return f"upstream status {status_code}"


def to_anthropic_payload(payload: dict[str, Any], *, default_max_tokens: int = 1024) -> dict[str, Any]:
    """把 OpenAI chat.completions 请求体转换为 Anthropic Messages 请求体。"""
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for msg in payload.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "user")
        content = msg.get("content")
        if role == "system":
            text = _content_to_text(content)
            if text:
                system_parts.append(text)
            continue
        if role == "tool":
            result_text = _content_to_text(content)
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": str(msg.get("tool_call_id") or ""),
                            "content": result_text,
                        }
                    ],
                }
            )
            continue
        blocks: list[dict[str, Any]] = []
        if role == "assistant":
            text = _content_to_text(content)
            if text:
                blocks.append({"type": "text", "text": text})
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(tc.get("id") or ""),
                        "name": str(fn.get("name") or ""),
                        "input": _parse_arguments(fn.get("arguments")),
                    }
                )
        else:
            text = _content_to_text(content)
            if text:
                blocks.append({"type": "text", "text": text})
        if blocks:
            messages.append({"role": "assistant" if role == "assistant" else "user", "content": blocks})

    max_tokens = payload.get("max_tokens") or payload.get("max_completion_tokens") or default_max_tokens
    body: dict[str, Any] = {
        "model": str(payload.get("model") or ""),
        "max_tokens": max(1, int(max_tokens)),
        "messages": messages,
    }
    if system_parts:
        body["system"] = "\n\n".join(system_parts)
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        body["top_p"] = payload["top_p"]
    stop = payload.get("stop")
    if isinstance(stop, str) and stop:
        body["stop_sequences"] = [stop]
    elif isinstance(stop, list) and stop:
        body["stop_sequences"] = [str(s) for s in stop]

    tools_in = payload.get("tools")
    if isinstance(tools_in, list) and tools_in:
        choice = payload.get("tool_choice")
        if choice != "none":
            converted: list[dict[str, Any]] = []
            for tool in tools_in:
                fn = (tool or {}).get("function") or {}
                if not fn.get("name"):
                    continue
                converted.append(
                    {
                        "name": fn["name"],
                        "description": fn.get("description") or "",
                        "input_schema": fn.get("parameters")
                        or {"type": "object", "properties": {}},
                    }
                )
            if converted:
                body["tools"] = converted
                if choice == "required":
                    body["tool_choice"] = {"type": "any"}
                elif isinstance(choice, dict):
                    name = (choice.get("function") or {}).get("name")
                    body["tool_choice"] = {"type": "tool", "name": name} if name else {"type": "auto"}
                else:
                    body["tool_choice"] = {"type": "auto"}
    return body


def from_anthropic_response(data: dict[str, Any], *, requested_model: str) -> dict[str, Any]:
    """把 Anthropic Messages 响应转换为 OpenAI chat.completion 响应。"""
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for block in data.get("content") or []:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            content_parts.append(str(block.get("text") or ""))
        elif btype == "thinking":
            reasoning_parts.append(str(block.get("thinking") or ""))
        elif btype == "tool_use":
            tool_calls.append(
                {
                    "id": str(block.get("id") or ""),
                    "type": "function",
                    "function": {
                        "name": str(block.get("name") or ""),
                        "arguments": json.dumps(block.get("input") or {}, ensure_ascii=False),
                    },
                }
            )
    message: dict[str, Any] = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "\n".join(reasoning_parts)
    if tool_calls:
        message["tool_calls"] = tool_calls
    raw_stop = str(data.get("stop_reason") or "end_turn")
    finish_reason = _STOP_REASON_MAP.get(raw_stop, "stop")
    if tool_calls:
        finish_reason = "tool_calls"
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("output_tokens") or 0)
    return {
        "id": str(data.get("id") or f"msg_{int(time.time())}"),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": str(data.get("model") or requested_model),
        "choices": [
            {"index": 0, "message": message, "finish_reason": finish_reason}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _sse(obj: dict[str, Any]) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


class AnthropicClient:
    """Anthropic 后端客户端：对外仍表现为 BackendClient（OpenAI 协议）。"""

    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str = "",
        timeout_s: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        root = base_url.rstrip("/")
        if root.endswith("/v1"):
            root = root[:-3]
        self._root = root
        headers = {
            "Content-Type": "application/json",
            "anthropic-version": _ANTHROPIC_VERSION,
        }
        if api_key:
            headers["x-api-key"] = api_key
        if extra_headers:
            headers.update(extra_headers)
        self._client = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(timeout_s),
            transport=transport,
        )

    async def aclose(self) -> None:
        """关闭底层 httpx 连接池。"""
        await self._client.aclose()

    async def list_models(self) -> list[str]:
        """GET /v1/models 返回 Anthropic 可用模型 id 列表。"""
        try:
            resp = await self._client.get(f"{self._root}/v1/models")
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc
        data = _safe_json(resp)
        if resp.status_code != 200:
            raise BackendError(
                _error_message(data, resp.status_code),
                status_code=resp.status_code,
                body=data,
            )
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise BackendError("invalid /models response", kind="protocol", retryable=False, body=data)
        return [
            str(item["id"])
            for item in data["data"]
            if isinstance(item, dict) and item.get("id")
        ]

    @staticmethod
    def _trace_headers(trace_id: str | None, parent_span_id: str | None) -> dict[str, str] | None:
        headers: dict[str, str] = {}
        if trace_id:
            headers["X-Trace-Id"] = trace_id
        if parent_span_id:
            headers["X-Parent-Span-Id"] = parent_span_id
        return headers or None

    async def chat_completion(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        """POST /v1/messages 并转换为 OpenAI 响应形状。"""
        body = to_anthropic_payload(payload)
        try:
            resp = await self._client.post(
                f"{self._root}/v1/messages",
                json=body,
                headers=self._trace_headers(trace_id, parent_span_id),
            )
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc
        data = _safe_json(resp)
        if resp.status_code != 200:
            raise BackendError(
                _error_message(data, resp.status_code),
                status_code=resp.status_code,
                body=data,
            )
        if not isinstance(data, dict):
            raise BackendError("invalid messages response", kind="protocol", retryable=False, body=data)
        return from_anthropic_response(data, requested_model=str(payload.get("model") or ""))

    async def chat_completion_stream(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> AsyncIterator[str]:
        """流式调用并把 Anthropic SSE 事件翻译为 OpenAI SSE chunk。"""
        body = to_anthropic_payload(payload)
        body["stream"] = True
        requested_model = str(payload.get("model") or "")
        include_usage = bool((payload.get("stream_options") or {}).get("include_usage"))
        try:
            async with self._client.stream(
                "POST",
                f"{self._root}/v1/messages",
                json=body,
                headers=self._trace_headers(trace_id, parent_span_id),
            ) as resp:
                if resp.status_code != 200:
                    raw = await resp.aread()
                    try:
                        err_body = json.loads(raw.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        err_body = raw.decode("utf-8", "replace")
                    raise BackendError(
                        _error_message(err_body, resp.status_code),
                        status_code=resp.status_code,
                        body=err_body,
                    )
                async for chunk in self._translate_stream(
                    resp, requested_model=requested_model, include_usage=include_usage
                ):
                    yield chunk
        except BackendError:
            raise
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc

    async def _translate_stream(
        self,
        resp: httpx.Response,
        *,
        requested_model: str,
        include_usage: bool,
    ) -> AsyncIterator[str]:
        msg_id = f"msg_{int(time.time())}"
        model = requested_model
        created = int(time.time())
        prompt_tokens = 0
        completion_tokens = 0
        finish_reason = "stop"
        next_tool_index = 0
        active_tool_index: int | None = None
        tool_calls_seen = False

        def chunk(delta: dict[str, Any], finish: str | None = None) -> str:
            return _sse(
                {
                    "id": msg_id,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
            )

        buffer = ""
        async for text in resp.aiter_text():
            buffer += text.replace("\r\n", "\n")
            while "\n\n" in buffer:
                event_text, buffer = buffer.split("\n\n", 1)
                data_obj: dict[str, Any] | None = None
                for line in event_text.splitlines():
                    if line.startswith("data:"):
                        raw = line[5:].strip()
                        if not raw:
                            continue
                        try:
                            data_obj = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                if not isinstance(data_obj, dict):
                    continue
                etype = data_obj.get("type")
                if etype == "message_start":
                    msg = data_obj.get("message") or {}
                    msg_id = str(msg.get("id") or msg_id)
                    model = str(msg.get("model") or model)
                    usage = msg.get("usage") or {}
                    prompt_tokens = int(usage.get("input_tokens") or prompt_tokens)
                    completion_tokens = int(usage.get("output_tokens") or completion_tokens)
                    yield chunk({"role": "assistant", "content": ""})
                elif etype == "content_block_start":
                    block = data_obj.get("content_block") or {}
                    if block.get("type") == "tool_use":
                        active_tool_index = next_tool_index
                        next_tool_index += 1
                        tool_calls_seen = True
                        yield chunk(
                            {
                                "tool_calls": [
                                    {
                                        "index": active_tool_index,
                                        "id": str(block.get("id") or ""),
                                        "type": "function",
                                        "function": {
                                            "name": str(block.get("name") or ""),
                                            "arguments": "",
                                        },
                                    }
                                ]
                            }
                        )
                elif etype == "content_block_delta":
                    delta = data_obj.get("delta") or {}
                    dtype = delta.get("type")
                    if dtype == "text_delta" and delta.get("text"):
                        yield chunk({"content": str(delta["text"])})
                    elif dtype == "thinking_delta" and delta.get("thinking"):
                        yield chunk({"reasoning_content": str(delta["thinking"])})
                    elif dtype == "input_json_delta" and active_tool_index is not None:
                        yield chunk(
                            {
                                "tool_calls": [
                                    {
                                        "index": active_tool_index,
                                        "function": {
                                            "arguments": str(delta.get("partial_json") or "")
                                        },
                                    }
                                ]
                            }
                        )
                elif etype == "content_block_stop":
                    active_tool_index = None
                elif etype == "message_delta":
                    delta = data_obj.get("delta") or {}
                    raw_stop = str(delta.get("stop_reason") or "")
                    if raw_stop:
                        finish_reason = _STOP_REASON_MAP.get(raw_stop, "stop")
                    usage = data_obj.get("usage") or {}
                    if usage.get("output_tokens") is not None:
                        completion_tokens = int(usage["output_tokens"])
                elif etype == "message_stop":
                    if tool_calls_seen:
                        finish_reason = "tool_calls"
                    yield chunk({}, finish=finish_reason)
                    if include_usage:
                        yield _sse(
                            {
                                "id": msg_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model,
                                "choices": [],
                                "usage": {
                                    "prompt_tokens": prompt_tokens,
                                    "completion_tokens": completion_tokens,
                                    "total_tokens": prompt_tokens + completion_tokens,
                                },
                            }
                        )
                    yield "data: [DONE]\n\n"


    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        """Anthropic 协议不支持 embeddings/rerank 等 JSON 端点，抛可回退错误。"""
        raise BackendError(
            f"anthropic backend does not support {path}",
            status_code=404,
            kind="protocol",
            retryable=True,
        )
