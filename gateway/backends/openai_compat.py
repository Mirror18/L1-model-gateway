"""OpenAI 兼容后端客户端：L0 引擎 / Ollama / 云端 API 共用同一实现。"""
from __future__ import annotations

from typing import Any, AsyncIterator

import httpx

from gateway.backends.base import BackendError


class OpenAICompatClient:
    """基于 httpx 的 OpenAI 兼容协议客户端。"""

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
        self.base_url = base_url.rstrip("/")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra_headers:
            headers.update(extra_headers)
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=httpx.Timeout(timeout_s),
            transport=transport,
        )

    async def aclose(self) -> None:
        """关闭底层 httpx 连接池。"""
        await self._client.aclose()

    async def list_models(self) -> list[str]:
        """GET /models，返回模型 id 列表。"""
        try:
            resp = await self._client.get("/models")
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc
        if resp.status_code != 200:
            raise BackendError(
                f"upstream status {resp.status_code}",
                status_code=resp.status_code,
                body=_safe_json(resp),
            )
        data = _safe_json(resp)
        if not isinstance(data, dict) or not isinstance(data.get("data"), list):
            raise BackendError("invalid /models response", kind="protocol", retryable=False, body=data)
        out: list[str] = []
        for item in data["data"]:
            if isinstance(item, dict) and item.get("id"):
                out.append(str(item["id"]))
        return out

    @staticmethod
    def _trace_headers(
        trace_id: str | None, parent_span_id: str | None = None
    ) -> dict[str, str] | None:
        """将网关的 trace_id 与父 span 透传到后端（层间契约）。"""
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
        """POST /chat/completions（非流式），原样返回上游 JSON。"""
        return await self.post_json(
            "/chat/completions", payload, trace_id=trace_id, parent_span_id=parent_span_id
        )

    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        """向任意 JSON POST 端点发请求（/chat/completions、/embeddings、/rerank）。"""
        try:
            resp = await self._client.post(
                path, json=payload,
                headers=self._trace_headers(trace_id, parent_span_id),
            )
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc
        data = _safe_json(resp)
        if resp.status_code != 200:
            message = _extract_error_message(data) or f"upstream status {resp.status_code}"
            raise BackendError(message, status_code=resp.status_code, body=data)
        if not isinstance(data, dict):
            raise BackendError("invalid json response", kind="protocol", retryable=False, body=data)
        return data

    async def chat_completion_stream(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> AsyncIterator[str]:
        """POST /chat/completions（stream=true），按 SSE 事件切分逐事件产出。

        在产出第一个事件之前完成状态码检查，因此 router 可在首字节前决定是否回退。
        """
        try:
            async with self._client.stream(
                "POST", "/chat/completions", json=payload,
                headers=self._trace_headers(trace_id, parent_span_id),
            ) as resp:
                if resp.status_code != 200:
                    raw = await resp.aread()
                    body = _parse_json_bytes(raw)
                    message = _extract_error_message(body) or f"upstream status {resp.status_code}"
                    raise BackendError(message, status_code=resp.status_code, body=body)
                buffer = ""
                async for chunk in resp.aiter_text():
                    buffer += chunk.replace("\r\n", "\n")
                    while "\n\n" in buffer:
                        event, buffer = buffer.split("\n\n", 1)
                        yield event + "\n\n"
                if buffer.strip():
                    yield buffer if buffer.endswith("\n\n") else buffer + "\n\n"
        except BackendError:
            raise
        except httpx.TimeoutException as exc:
            raise BackendError(f"timeout: {exc}", kind="timeout") from exc
        except httpx.HTTPError as exc:
            raise BackendError(f"connect error: {exc}", kind="connect") from exc


def _parse_json_bytes(raw: bytes) -> Any:
    """把字节体解析为 JSON，失败返回 None 或原始文本。"""
    import json

    try:
        return json.loads(raw.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return raw.decode("utf-8", "replace")


def _safe_json(resp: httpx.Response) -> Any:
    """尝试解析响应 JSON，失败返回 None。"""
    try:
        return resp.json()
    except ValueError:
        return None


def _extract_error_message(body: Any) -> str | None:
    """从 OpenAI 风格错误体里提取 message。"""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
        if body.get("message"):
            return str(body["message"])
    return None
