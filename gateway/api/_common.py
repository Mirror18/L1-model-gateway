"""网关 API 层共享辅助：上下文读取、时间/耗时、Trace 记录与错误响应。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse

from gateway.api.context import AppContext
from gateway.api.errors import error_response
from gateway.api.trace import emit_llm_event
from gateway.core.usage import record_usage
from gateway.store.postgres import ApiKeyRecord




def _ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _utc_seconds_ago_iso(seconds: int) -> str:
    moment = datetime.now(timezone.utc) - timedelta(seconds=seconds)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms_since(start: float) -> float:
    return (time.perf_counter() - start) * 1000.0


def _trace(
    ctx: AppContext,
    *,
    trace_id: str,
    model: str,
    span_id: str | None = None,
    parent_id: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    status: str = "ok",
    error: str | None = None,
    attrs: dict[str, Any] | None = None,
) -> None:
    emit_llm_event(
        trace_id=trace_id,
        span_id=span_id,
        parent_id=parent_id,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=cost_usd,
        latency_ms=latency_ms,
        status=status,
        error=error,
        attrs=attrs or {},
        trace_dir=ctx.config.server.trace_dir,
    )


def _record_error(
    ctx: AppContext,
    *,
    trace_id: str,
    key: ApiKeyRecord,
    requested_model: str,
    code: str,
    message: str,
    latency_ms: float,
    attempts: int = 0,
    backend_name: str = "",
    backend_errors: list[dict[str, Any]] | None = None,
    stream: bool = False,
    span_id: str | None = None,
    parent_id: str | None = None,
) -> None:
    """错误请求的 usage 行（成本 0）与 Trace 事件。"""
    err_text = f"{code}: {message}"
    record_usage(
        ctx.store,
        trace_id=trace_id,
        key_id=key.id,
        tenant=key.tenant,
        requested_model=requested_model,
        backend_name=backend_name,
        latency_ms=latency_ms,
        status="error",
        error=err_text,
        attempts=attempts,
        stream=stream,
    )
    _trace(
        ctx,
        trace_id=trace_id,
        span_id=span_id,
        parent_id=parent_id,
        model=requested_model,
        latency_ms=latency_ms,
        status="error",
        error=err_text,
        attrs={
            "backend": backend_name or None,
            "key_id": key.id,
            "tenant": key.tenant,
            "stream": stream,
            "attempts": attempts,
            "error_code": code,
            "backend_errors": backend_errors or [],
        },
    )


def _reject(
    ctx: AppContext,
    *,
    trace_id: str,
    key: ApiKeyRecord,
    requested_model: str,
    status_code: int,
    message: str,
    error_type: str,
    code: str,
    latency_ms: float,
    headers: dict[str, str] | None = None,
    stream: bool = False,
    span_id: str | None = None,
    parent_id: str | None = None,
) -> JSONResponse:
    """限流/配额/参数类拒绝：落 usage + Trace，返回 OpenAI 错误体。"""
    _record_error(
        ctx,
        trace_id=trace_id,
        key=key,
        requested_model=requested_model,
        code=code,
        message=message,
        latency_ms=latency_ms,
        stream=stream,
        span_id=span_id,
        parent_id=parent_id,
    )
    hdrs = {"X-Trace-Id": trace_id}
    if headers:
        hdrs.update(headers)
    return error_response(status_code, message, error_type=error_type, code=code, headers=hdrs)


def _usage_from_body(body: Any) -> tuple[int, int]:
    """从响应体提取 (prompt_tokens, completion_tokens)。"""
    if isinstance(body, dict) and isinstance(body.get("usage"), dict):
        usage = body["usage"]
        return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    return 0, 0
