"""路由核心：按模型名选候选后端、冷却（cooldown）与 1 级失败回退。"""
from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable

from gateway.backends.anthropic import AnthropicClient
from gateway.backends.base import BackendClient, BackendError
from gateway.backends.openai_compat import OpenAICompatClient
from gateway.config import RoutingConfig
from gateway.store.postgres import BackendRecord, Store


class GatewayError(Exception):
    """对外的网关错误，携带 HTTP 状态码与 OpenAI 风格错误字段。"""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_type: str = "invalid_request_error",
        code: str = "gateway_error",
        passthrough_body: Any = None,
        attempts: int = 0,
        backend_errors: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.error_type = error_type
        self.code = code
        self.passthrough_body = passthrough_body
        self.attempts = attempts
        self.backend_errors = backend_errors or []


@dataclass
class BackendHealth:
    """单个后端的内存失败计数与冷却状态（不持久化）。"""

    failures: deque[float] = field(default_factory=deque)
    cooldown_until: float = 0.0

    def record_failure(
        self, now: float, allowed_fails: int, fail_window_s: float, cooldown_s: float
    ) -> None:
        """记一次可回退失败；窗口内达阈值则进入冷却并清空计数。"""
        self.failures.append(now)
        while self.failures and now - self.failures[0] > fail_window_s:
            self.failures.popleft()
        if len(self.failures) >= allowed_fails:
            self.cooldown_until = now + cooldown_s
            self.failures.clear()

    def record_success(self) -> None:
        """成功即清空失败计数与冷却。"""
        self.failures.clear()
        self.cooldown_until = 0.0

    def failing_count(self, now: float, fail_window_s: float) -> int:
        """当前窗口内失败次数。"""
        while self.failures and now - self.failures[0] > fail_window_s:
            self.failures.popleft()
        return len(self.failures)

    def cooldown_remaining(self, now: float) -> float:
        """剩余冷却秒数（0 表示未冷却）。"""
        return max(0.0, self.cooldown_until - now)


@dataclass
class RouteResult:
    """非流式路由结果。"""

    response: dict[str, Any]
    backend: BackendRecord
    upstream_model: str
    attempts: int
    backend_errors: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class StreamSession:
    """流式路由结果：先把首事件取到再返回，保证回退只发生在首字节之前。"""

    backend: BackendRecord
    upstream_model: str
    attempts: int
    first_event: str | None
    events: AsyncIterator[str]
    backend_errors: list[dict[str, Any]] = field(default_factory=list)

    async def iter_events(self) -> AsyncIterator[str]:
        """按顺序产出首事件与后续事件。"""
        if self.first_event is not None:
            yield self.first_event
        async for ev in self.events:
            yield ev


class Router:
    """候选选择 + 冷却 + 失败回退；不依赖 HTTP 框架。"""

    def __init__(
        self,
        store: Store,
        routing: RoutingConfig,
        *,
        client_factory: Callable[[BackendRecord], BackendClient] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._routing = routing
        self._client_factory = client_factory or self._default_client
        self._clock = clock
        self._clients: dict[str, BackendClient] = {}
        self._client_keys: dict[str, tuple[Any, ...]] = {}
        self._retired: list[BackendClient] = []
        self._health: dict[str, BackendHealth] = {}
        self._backends: list[BackendRecord] = []
        self._rr_counters: dict[tuple[str, int], int] = {}
        self.refresh()

    @staticmethod
    def _default_client(record: BackendRecord) -> BackendClient:
        if record.type == "anthropic":
            return AnthropicClient(
                name=record.name,
                base_url=record.base_url,
                api_key=record.resolved_api_key(),
                timeout_s=record.timeout_s,
                extra_headers=dict(getattr(record, "extra_headers", {}) or {}),
            )
        return OpenAICompatClient(
            name=record.name,
            base_url=record.base_url,
            api_key=record.resolved_api_key(),
            timeout_s=record.timeout_s,
            extra_headers=dict(getattr(record, "extra_headers", {}) or {}),
        )

    @staticmethod
    def _client_key(record: BackendRecord) -> tuple[Any, ...]:
        return (
            record.type,
            record.base_url,
            record.resolved_api_key(),
            record.timeout_s,
            tuple(sorted((getattr(record, "extra_headers", {}) or {}).items())),
        )

    def refresh(self) -> None:
        """从 DB 重新加载后端；连接参数未变的后端复用已有客户端，保留冷却状态。"""
        records = self._store.list_backends()
        new_clients: dict[str, BackendClient] = {}
        new_keys: dict[str, tuple[Any, ...]] = {}
        for rec in records:
            key = self._client_key(rec)
            existing = self._clients.get(rec.name)
            if existing is not None and self._client_keys.get(rec.name) == key:
                new_clients[rec.name] = existing
                new_keys[rec.name] = key
            else:
                if existing is not None:
                    self._retired.append(existing)
                new_clients[rec.name] = self._client_factory(rec)
                new_keys[rec.name] = key
        for name, client in self._clients.items():
            if name not in new_clients and client not in self._retired:
                self._retired.append(client)
        for name in list(self._health):
            if name not in {r.name for r in records}:
                self._health.pop(name, None)
        self._clients = new_clients
        self._client_keys = new_keys
        self._backends = records

    async def aclose(self) -> None:
        """关闭所有后端客户端（含已被替换的旧客户端）。"""
        clients = list(self._clients.values()) + self._retired
        self._clients = {}
        self._retired = []
        for client in clients:
            await client.aclose()

    def backends(self) -> list[BackendRecord]:
        """当前已加载的后端列表。"""
        return list(self._backends)

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        """管理面用的冷却状态快照。"""
        now = self._clock()
        out: dict[str, dict[str, Any]] = {}
        for name, h in self._health.items():
            out[name] = {
                "cooldown_remaining_s": round(h.cooldown_remaining(now), 2),
                "failing_count": h.failing_count(now, self._routing.fail_window_s),
            }
        return out

    def _health_for(self, name: str) -> BackendHealth:
        h = self._health.get(name)
        if h is None:
            h = BackendHealth()
            self._health[name] = h
        return h

    def _weighted_group_order(
        self, requested_model: str, priority: int, group: list[BackendRecord]
    ) -> list[BackendRecord]:
        """同优先级内按 weight 做确定性加权轮转（smooth 槽位轮转）。"""
        ordered = sorted(group, key=lambda b: b.name)
        if len(ordered) == 1:
            return ordered
        slots: list[BackendRecord] = []
        max_weight = max(max(1, b.weight) for b in ordered)
        for idx in range(max_weight):
            for b in ordered:
                if max(1, b.weight) > idx:
                    slots.append(b)
        key = (requested_model, priority)
        tick = self._rr_counters.get(key, 0)
        self._rr_counters[key] = tick + 1
        start = tick % len(slots)
        rotated = slots[start:] + slots[:start]
        seen: set[str] = set()
        result: list[BackendRecord] = []
        for b in rotated:
            if b.name not in seen:
                seen.add(b.name)
                result.append(b)
        return result

    def candidates(self, requested_model: str) -> list[BackendRecord]:
        """返回命中该模型的 enabled 后端：未冷却在前、冷却中在后；组内按 priority + 加权轮转排序。"""
        now = self._clock()
        matched = [
            b
            for b in self._backends
            if b.enabled and (requested_model in b.models or "*" in b.models)
        ]
        by_priority: dict[int, list[BackendRecord]] = {}
        for b in matched:
            by_priority.setdefault(b.priority, []).append(b)
        ordered: list[BackendRecord] = []
        for priority in sorted(by_priority):
            ordered.extend(
                self._weighted_group_order(requested_model, priority, by_priority[priority])
            )
        fresh = [b for b in ordered if self._health_for(b.name).cooldown_remaining(now) <= 0]
        cooling = [b for b in ordered if self._health_for(b.name).cooldown_remaining(now) > 0]
        return fresh + cooling

    async def probe_backend(self, record: BackendRecord) -> dict[str, Any]:
        """连通性探活：新建临时客户端调用 list_models，返回耗时与模型列表。"""
        client = self._client_factory(record)
        started = time.perf_counter()
        try:
            try:
                models = await client.list_models()
            except BackendError as exc:
                # Anthropic 等无 /models 端点时用一次极小请求确认连通
                if record.type == "anthropic" and exc.status_code == 404:
                    await client.chat_completion(
                        {
                            "model": record.models[0] if record.models else "",
                            "messages": [{"role": "user", "content": "ping"}],
                            "max_tokens": 1,
                        }
                    )
                    models = list(record.models)
                else:
                    raise
            latency_ms = (time.perf_counter() - started) * 1000.0
            return {
                "ok": True,
                "latency_ms": round(latency_ms, 2),
                "models": list(models) if models else list(record.models),
                "error": None,
            }
        except BackendError as exc:
            latency_ms = (time.perf_counter() - started) * 1000.0
            return {
                "ok": False,
                "latency_ms": round(latency_ms, 2),
                "models": [],
                "error": exc.message[:300],
                "status_code": exc.status_code,
            }
        except Exception as exc:  # noqa: BLE001 - 探活失败不抛给管理面
            latency_ms = (time.perf_counter() - started) * 1000.0
            return {
                "ok": False,
                "latency_ms": round(latency_ms, 2),
                "models": [],
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
        finally:
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def upstream_model(backend: BackendRecord, requested_model: str) -> str:
        """按 model_map 把对外模型名映射为上游模型名。"""
        return backend.model_map.get(requested_model, requested_model)

    def _error_entry(self, backend: BackendRecord, exc: BackendError) -> dict[str, Any]:
        return {"backend": backend.name, **exc.brief()}

    def _record(
        self, backend: BackendRecord, exc: BackendError, errors: list[dict[str, Any]]
    ) -> None:
        if exc.retryable:
            self._health_for(backend.name).record_failure(
                self._clock(),
                self._routing.allowed_fails,
                self._routing.fail_window_s,
                self._routing.cooldown_s,
            )
        errors.append(self._error_entry(backend, exc))

    def _raise_client_error(self, exc: BackendError, errors: list[dict[str, Any]], attempts: int) -> None:
        """上游 4xx（不可回退）→ 透传状态码与原始错误体。"""
        status = exc.status_code or 400
        body = exc.body if isinstance(exc.body, dict) and isinstance(exc.body.get("error"), dict) else None
        raise GatewayError(
            status,
            exc.message,
            error_type="invalid_request_error",
            code="upstream_client_error",
            passthrough_body=body,
            attempts=attempts,
            backend_errors=errors,
        )

    def _raise_exhausted(
        self, errors: list[dict[str, Any]], attempts: int
    ) -> None:
        """所有候选都失败后的错误映射。"""
        last = errors[-1] if errors else {}
        status = last.get("status_code")
        if status == 429:
            raise GatewayError(
                429,
                "upstream rate limited; retry later",
                error_type="rate_limit_error",
                code="upstream_rate_limited",
                attempts=attempts,
                backend_errors=errors,
            )
        if status in (401, 403):
            raise GatewayError(
                502,
                "upstream backend authentication failed",
                error_type="gateway_error",
                code="backend_auth_error",
                attempts=attempts,
                backend_errors=errors,
            )
        raise GatewayError(
            502,
            f"all candidate backends failed: {last.get('message', 'unknown error')}",
            error_type="gateway_error",
            code="all_backends_failed",
            attempts=attempts,
            backend_errors=errors,
        )

    async def chat(
        self,
        payload: dict[str, Any],
        requested_model: str,
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> RouteResult:
        """非流式路由与回退，最多尝试 routing.max_attempts 个候选后端。

        chat 走各 client 的 chat_completion（anthropic 渠道在 client 内做协议
        转换），而非统一 post_json（anthropic 不支持 /chat/completions 端点）。
        """
        candidates = self.candidates(requested_model)
        if not candidates:
            raise GatewayError(
                404,
                f"model not found: {requested_model}",
                error_type="invalid_request_error",
                code="model_not_found",
            )
        errors: list[dict[str, Any]] = []
        attempts = 0
        for backend in candidates[: self._routing.max_attempts]:
            attempts += 1
            upstream = self.upstream_model(backend, requested_model)
            client = self._clients[backend.name]
            call_payload = dict(payload)
            call_payload["model"] = upstream
            try:
                data = await client.chat_completion(
                    call_payload,
                    trace_id=trace_id,
                    parent_span_id=parent_span_id,
                )
            except BackendError as exc:
                self._record(backend, exc, errors)
                if not exc.retryable:
                    self._raise_client_error(exc, errors, attempts)
                continue
            self._health_for(backend.name).record_success()
            return RouteResult(
                response=data,
                backend=backend,
                upstream_model=upstream,
                attempts=attempts,
                backend_errors=errors,
            )
        self._raise_exhausted(errors, attempts)
        raise AssertionError("unreachable")

    async def post_json(
        self,
        path: str,
        payload: dict[str, Any],
        requested_model: str,
        *,
        kind: str = "chat",
        candidates: list[BackendRecord] | None = None,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> RouteResult:
        """向候选后端转发任意 JSON POST（chat / embeddings / rerank），带回退与冷却。"""
        candidates = candidates if candidates is not None else self.candidates(requested_model)
        if not candidates:
            raise GatewayError(
                404,
                f"model not found: {requested_model}",
                error_type="invalid_request_error",
                code="model_not_found",
            )
        errors: list[dict[str, Any]] = []
        attempts = 0
        for backend in candidates[: self._routing.max_attempts]:
            attempts += 1
            upstream = self.upstream_model(backend, requested_model)
            client = self._clients[backend.name]
            call_payload = dict(payload)
            call_payload["model"] = upstream
            try:
                data = await client.post_json(
                    path,
                    call_payload,
                    trace_id=trace_id,
                    parent_span_id=parent_span_id,
                )
            except BackendError as exc:
                self._record(backend, exc, errors)
                if not exc.retryable:
                    self._raise_client_error(exc, errors, attempts)
                continue
            self._health_for(backend.name).record_success()
            return RouteResult(
                response=data,
                backend=backend,
                upstream_model=upstream,
                attempts=attempts,
                backend_errors=errors,
            )
        self._raise_exhausted(errors, attempts)
        raise AssertionError("unreachable")

    async def chat_stream(
        self,
        payload: dict[str, Any],
        requested_model: str,
        *,
        trace_id: str | None = None,
        parent_span_id: str | None = None,
    ) -> StreamSession:
        """流式路由与回退：先取首事件确认建连成功，再交给调用方逐块透传。"""
        candidates = self.candidates(requested_model)
        if not candidates:
            raise GatewayError(
                404,
                f"model not found: {requested_model}",
                error_type="invalid_request_error",
                code="model_not_found",
            )
        errors: list[dict[str, Any]] = []
        attempts = 0
        for backend in candidates[: self._routing.max_attempts]:
            attempts += 1
            upstream = self.upstream_model(backend, requested_model)
            client = self._clients[backend.name]
            call_payload = dict(payload)
            call_payload["model"] = upstream
            iterator = client.chat_completion_stream(
                call_payload, trace_id=trace_id, parent_span_id=parent_span_id
            )
            try:
                first_event: str | None = await anext(iterator)
            except StopAsyncIteration:
                first_event = None
            except BackendError as exc:
                self._record(backend, exc, errors)
                if not exc.retryable:
                    self._raise_client_error(exc, errors, attempts)
                await _close_iterator(iterator)
                continue
            self._health_for(backend.name).record_success()
            return StreamSession(
                backend=backend,
                upstream_model=upstream,
                attempts=attempts,
                first_event=first_event,
                events=iterator,
                backend_errors=errors,
            )
        self._raise_exhausted(errors, attempts)
        raise AssertionError("unreachable")


async def _close_iterator(iterator: AsyncIterator[str]) -> None:
    """尽量关闭未消费完的异步生成器。"""
    aclose = getattr(iterator, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # noqa: BLE001 - 清理阶段的异常不影响主流程
            pass
