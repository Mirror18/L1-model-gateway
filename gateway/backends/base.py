"""后端适配协议与错误类型定义（不依赖 core/store/api）。"""
from __future__ import annotations

from typing import Any, AsyncIterator, Protocol

# 可回退的上游状态码：连接/超时类错误在 BackendError 里另行标记。
# 401/403 表示该后端的凭据或权限配置错误，属于后端问题（不是客户端 Key 错）。
RETRYABLE_UPSTREAM_STATUSES = frozenset({401, 403, 408, 429})


def is_retryable_status(status_code: int) -> bool:
    """上游 HTTP 状态码是否触发回退（借鉴 one-api shouldRetry）。"""
    return status_code in RETRYABLE_UPSTREAM_STATUSES or status_code >= 500


class BackendError(Exception):
    """后端调用失败。retryable 决定是否尝试下一个候选后端。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        kind: str = "http",
        retryable: bool | None = None,
        body: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.kind = kind  # connect | timeout | http | protocol
        self.body = body
        if retryable is None:
            if status_code is not None:
                retryable = is_retryable_status(status_code)
            else:
                retryable = kind in ("connect", "timeout")
        self.retryable = retryable

    def brief(self) -> dict[str, Any]:
        """Trace/日志用的简短描述。"""
        return {
            "kind": self.kind,
            "status_code": self.status_code,
            "message": self.message[:200],
            "retryable": self.retryable,
        }


class BackendClient(Protocol):
    """OpenAI 兼容后端客户端协议。"""

    name: str

    async def list_models(self) -> list[str]:
        """返回该后端声明的模型 id 列表。"""
        ...

    async def chat_completion(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        """非流式 chat completion，返回上游 JSON 响应体。

        `trace_id` 非空时通过 `X-Trace-Id` 透传给后端，供下游落同一条链路。
        """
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
        """向该后端的任意 JSON POST 端点发请求（/embeddings、/rerank 等）。"""
        ...

    def chat_completion_stream(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> AsyncIterator[str]:
        """流式 chat completion，逐事件产出 SSE 文本（每个事件以空行结束）。"""
        ...

    async def aclose(self) -> None:
        """释放底层 HTTP 连接。"""
        ...
