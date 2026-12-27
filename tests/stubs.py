"""测试用后端 stub：不发起真实网络请求。"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Callable

from gateway.backends.base import BackendError
from gateway.config import BackendConfig, RoutingConfig
from gateway.core.router import Router
from gateway.store.postgres import BackendRecord, Store


def sse_event(obj: Any) -> str:
    """构造一个 SSE data 事件文本。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


def default_completion(model: str = "m", content: str = "ok", prompt: int = 3, completion: int = 4):
    """构造 OpenAI 风格非流式响应体。"""
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
        },
    }


def default_stream_events(text: str = "hi", prompt: int = 3, completion: int = 4) -> list[str]:
    """构造一段含内容 chunk、usage chunk 与 [DONE] 的 SSE 事件列表。"""
    return [
        sse_event({"id": "c1", "object": "chat.completion.chunk", "model": "m",
                   "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}),
        sse_event({"id": "c1", "object": "chat.completion.chunk", "model": "m",
                   "choices": [], "usage": {"prompt_tokens": prompt, "completion_tokens": completion,
                                            "total_tokens": prompt + completion}}),
        "data: [DONE]\n\n",
    ]


class FakeClient:
    """可编排返回值的后端客户端 stub。

    chat_script / stream_script 的元素可以是：
      - dict / list[str]：直接作为结果；
      - BackendError：触发一次失败；
      - callable(payload) -> 结果或 BackendError。
    脚本耗尽后使用 default_* 行为。
    """

    def __init__(
        self,
        name: str,
        *,
        chat_script: list[Any] | None = None,
        stream_script: list[Any] | None = None,
        models: list[str] | None = None,
    ) -> None:
        self.name = name
        self.models = models or []
        self.chat_script = list(chat_script or [])
        self.stream_script = list(stream_script or [])
        self.calls: list[dict[str, Any]] = []
        self.trace_ids: list[str | None] = []
        self.parent_span_ids: list[str | None] = []
        self.closed = False

    @staticmethod
    def _resolve(item: Any, payload: dict[str, Any]) -> Any:
        if callable(item):
            item = item(payload)
        if isinstance(item, BackendError):
            raise item
        return item

    async def list_models(self) -> list[str]:
        return list(self.models)

    async def chat_completion(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(dict(payload))
        self.trace_ids.append(trace_id)
        self.parent_span_ids.append(parent_span_id)
        if self.chat_script:
            item = self._resolve(self.chat_script.pop(0), payload)
            return item
        return default_completion(model=str(payload.get("model", "m")))

    async def chat_completion_stream(
        self,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> AsyncIterator[str]:
        self.calls.append(dict(payload))
        self.trace_ids.append(trace_id)
        self.parent_span_ids.append(parent_span_id)
        if self.stream_script:
            item = self._resolve(self.stream_script.pop(0), payload)
            events = item
        else:
            events = default_stream_events()
        for ev in events:
            yield ev

    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append(dict(payload))
        self.trace_ids.append(trace_id)
        self.parent_span_ids.append(parent_span_id)
        if self.chat_script:
            return self._resolve(self.chat_script.pop(0), payload)
        if path == "/embeddings":
            inputs = payload.get("input")
            texts = [inputs] if isinstance(inputs, str) else list(inputs or [])
            return {
                "object": "list",
                "data": [
                    {"object": "embedding", "index": i, "embedding": [0.1, 0.2, 0.3]}
                    for i in range(len(texts))
                ],
                "model": str(payload.get("model", "m")),
                "usage": {"prompt_tokens": len(texts), "total_tokens": len(texts)},
            }
        if path == "/rerank":
            docs = list(payload.get("documents") or [])
            return {
                "model": str(payload.get("model", "m")),
                "results": [
                    {"index": i, "relevance_score": round(1.0 - i * 0.1, 4)}
                    for i in range(len(docs))
                ],
            }
        return default_completion(model=str(payload.get("model", "m")))

    async def aclose(self) -> None:
        self.closed = True


def make_store(tmp_path, backends: list[BackendConfig]) -> Store:
    """建临时 DB 并 seed 后端。"""
    from tests.conftest import TEST_DB_URL, TEST_SCHEMA

    store = Store(TEST_DB_URL, schema=TEST_SCHEMA)
    store.verify_schema()
    with store._pool.connection() as conn:
        conn.execute("DELETE FROM backends")
    store.seed_backends(backends)
    return store


def make_router(
    tmp_path,
    backends: list[BackendConfig],
    clients: dict[str, FakeClient],
    *,
    routing: RoutingConfig | None = None,
    clock: Callable[[], float] | None = None,
) -> tuple[Router, Store]:
    """用 FakeClient 工厂构造 Router。"""
    store = make_store(tmp_path, backends)
    kwargs: dict[str, Any] = {
        "client_factory": lambda rec: clients[rec.name],
    }
    if routing is not None:
        kwargs["routing"] = routing
    else:
        kwargs["routing"] = RoutingConfig()
    if clock is not None:
        kwargs["clock"] = clock
    router = Router(store, **kwargs)
    return router, store


def backend(
    name: str,
    models: list[str],
    *,
    priority: int = 10,
    enabled: bool = True,
    model_map: dict[str, str] | None = None,
    price_input: float = 0.0,
    price_output: float = 0.0,
    base_url: str | None = None,
    weight: int = 1,
    context_window: int = 0,
    max_output_tokens: int = 0,
    model_types: dict[str, str] | None = None,
) -> BackendConfig:
    """构造测试用 BackendConfig。"""
    return BackendConfig(
        name=name,
        base_url=base_url or f"http://127.0.0.1:9/{name}/v1",
        models=models,
        model_map=model_map or {},
        priority=priority,
        weight=weight,
        enabled=enabled,
        price_input_per_1m_usd=price_input,
        price_output_per_1m_usd=price_output,
        context_window=context_window,
        max_output_tokens=max_output_tokens,
        model_types=dict(model_types or {}),
    )


def records(store: Store) -> list[BackendRecord]:
    """按存储顺序返回后端记录。"""
    return store.list_backends()
