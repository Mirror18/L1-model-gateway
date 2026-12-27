"""OpenAI 兼容入口：/v1/models 与 /v1/chat/completions（非流式 + SSE 透传 + 记账 + Trace）。"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from gateway.api.context import AppContext
from gateway.api.errors import error_response, gateway_error_response
from gateway.api.trace import emit_llm_event, generate_span_id, generate_trace_id
from gateway.core import auth
from gateway.core.router import GatewayError, StreamSession
from gateway.core.usage import record_usage
from gateway.store.postgres import ApiKeyRecord, utc_day_start_iso

router = APIRouter()

_CREATED = 1700000000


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


@router.get("/v1/models")
async def list_models(request: Request) -> Response:
    """聚合所有 enabled 后端的对外模型名（去重排序）。"""
    ctx = _ctx(request)
    key = auth.verify_key(ctx.store, auth.parse_bearer(request.headers.get("authorization")))
    if key is None:
        return error_response(
            401,
            "invalid or missing API key",
            error_type="authentication_error",
            code="invalid_api_key",
        )
    models = sorted(
        {
            m
            for b in ctx.router.backends()
            if b.enabled
            for m in b.models
            if m != "*"
        }
    )
    return JSONResponse(
        content={
            "object": "list",
            "data": [
                {"id": m, "object": "model", "created": _CREATED, "owned_by": "gateway"}
                for m in models
            ],
        }
    )


def _event_data(event: str) -> tuple[str, Any]:
    """解析单个 SSE 事件的 data 行，返回 (kind, obj)。"""
    for line in event.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            if raw == "[DONE]":
                return "done", None
            try:
                return "json", json.loads(raw)
            except json.JSONDecodeError:
                return "raw", raw
    return "other", None


def _usage_from_body(body: Any) -> tuple[int, int]:
    """从响应体提取 (prompt_tokens, completion_tokens)。"""
    if isinstance(body, dict) and isinstance(body.get("usage"), dict):
        usage = body["usage"]
        return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    return 0, 0


async def _event_stream(
    ctx: AppContext,
    session: StreamSession,
    *,
    key: ApiKeyRecord,
    requested_model: str,
    trace_id: str,
    start: float,
    today: str,
    reservation: int,
    client_wants_usage: bool,
    span_id: str | None = None,
    parent_id: str | None = None,
) -> AsyncIterator[str]:
    """逐块透传 SSE（不缓冲），旁路采集 usage，结束后记账并释放预扣。"""
    ttft_ms: float | None = None
    prompt_tokens = 0
    completion_tokens = 0
    usage_obj: dict[str, Any] | None = None
    status = "ok"
    error: str | None = None
    first = True
    try:
        async for event in session.iter_events():
            if first:
                first = False
                ttft_ms = _ms_since(start)
            kind, obj = _event_data(event)
            if kind == "json" and isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
                usage_obj = obj["usage"]
                # 客户端未请求 include_usage 时，吞掉仅含 usage 的末 chunk
                if not client_wants_usage and not obj.get("choices"):
                    continue
            yield event
    except Exception as exc:  # noqa: BLE001 - 流中断时记账为错误，不再抛出
        status = "error"
        error = f"stream error: {type(exc).__name__}: {exc}"
    finally:
        latency_ms = _ms_since(start)
        if isinstance(usage_obj, dict):
            prompt_tokens = int(usage_obj.get("prompt_tokens") or 0)
            completion_tokens = int(usage_obj.get("completion_tokens") or 0)
        rec = record_usage(
            ctx.store,
            trace_id=trace_id,
            key_id=key.id,
            tenant=key.tenant,
            requested_model=requested_model,
            upstream_model=session.upstream_model,
            backend=session.backend,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            ttft_ms=ttft_ms,
            status=status,
            error=error,
            attempts=session.attempts,
            stream=True,
        )
        ctx.limiter.release_quota(key.id, reservation, today)
        _trace(
            ctx,
            trace_id=trace_id,
            span_id=span_id,
            parent_id=parent_id,
            model=requested_model,
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cost_usd=rec.cost_usd,
            latency_ms=latency_ms,
            status=status,
            error=error,
            attrs={
                "backend": session.backend.name,
                "upstream_model": session.upstream_model,
                "key_id": key.id,
                "tenant": key.tenant,
                "stream": True,
                "ttft_ms": None if ttft_ms is None else round(ttft_ms, 2),
                "attempts": session.attempts,
                "backend_errors": session.backend_errors,
            },
        )


@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Response:
    """鉴权 → RPM/配额预扣 → 路由（回退/冷却）→ 记账 → Trace → 返回。"""
    ctx = _ctx(request)
    trace_id = request.headers.get("x-trace-id") or generate_trace_id()
    parent_id = request.headers.get("x-parent-span-id")
    l1_span_id = generate_span_id()
    start = time.perf_counter()

    key = auth.verify_key(ctx.store, auth.parse_bearer(request.headers.get("authorization")))
    if key is None:
        _trace(
            ctx,
            trace_id=trace_id,
            span_id=l1_span_id,
            parent_id=parent_id,
            model="",
            latency_ms=_ms_since(start),
            status="error",
            error="invalid_api_key: invalid or missing API key",
            attrs={"error_stage": "auth", "error_code": "invalid_api_key"},
        )
        return error_response(
            401,
            "invalid or missing API key",
            error_type="authentication_error",
            code="invalid_api_key",
            headers={"X-Trace-Id": trace_id},
        )

    requested_model = ""
    today = _utc_today()
    reserved = 0
    stream = False
    try:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = None
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("model"), str)
            or not body.get("model")
            or not isinstance(body.get("messages"), list)
        ):
            return _reject(
                ctx,
                trace_id=trace_id,
                span_id=l1_span_id,
                parent_id=parent_id,
                key=key,
                requested_model=requested_model,
                status_code=400,
                message="invalid request body: 'model' (string) and 'messages' (list) are required",
                error_type="invalid_request_error",
                code="invalid_request",
                latency_ms=_ms_since(start),
            )
        requested_model = body["model"]
        stream = bool(body.get("stream", False))

        # RPM 滑动窗口
        allowed, retry_after = ctx.limiter.check_rpm(key.id, key.rpm_limit)
        if not allowed:
            headers = {"Retry-After": str(max(1, int(retry_after + 0.999)))}
            return _reject(
                ctx,
                trace_id=trace_id,
                span_id=l1_span_id,
                parent_id=parent_id,
                key=key,
                requested_model=requested_model,
                status_code=429,
                message="rate limit exceeded: too many requests per minute",
                error_type="rate_limit_error",
                code="rate_limit_exceeded",
                latency_ms=_ms_since(start),
                headers=headers,
                stream=stream,
            )

        # TPM 滑动窗口（按 usage 表最近 60s 的 token 实际用量判定）
        if key.tpm_limit > 0:
            used_last_minute = ctx.store.sum_tokens_since(
                key.id, _utc_seconds_ago_iso(60)
            )
            if used_last_minute >= key.tpm_limit:
                return _reject(
                    ctx,
                    trace_id=trace_id,
                    span_id=l1_span_id,
                    parent_id=parent_id,
                    key=key,
                    requested_model=requested_model,
                    status_code=429,
                    message="rate limit exceeded: too many tokens per minute",
                    error_type="rate_limit_error",
                    code="tpm_limit_exceeded",
                    latency_ms=_ms_since(start),
                    headers={"Retry-After": "60"},
                    stream=stream,
                )

        # 每日成本预算
        if key.daily_cost_budget_usd > 0:
            spent_today = ctx.store.sum_cost_since(key.id, utc_day_start_iso(today))
            if spent_today >= key.daily_cost_budget_usd:
                return _reject(
                    ctx,
                    trace_id=trace_id,
                    span_id=l1_span_id,
                    parent_id=parent_id,
                    key=key,
                    requested_model=requested_model,
                    status_code=429,
                    message="daily cost budget exceeded",
                    error_type="rate_limit_error",
                    code="budget_exceeded",
                    latency_ms=_ms_since(start),
                    stream=stream,
                )

        # 每日 token 配额预扣
        used_today = ctx.store.sum_tokens_since(key.id, utc_day_start_iso(today))
        max_tokens = body.get("max_tokens")
        reserve_req = (
            max_tokens
            if isinstance(max_tokens, int) and max_tokens > 0
            else ctx.config.limits.default_reserve_tokens
        )
        allowed, reserved = ctx.limiter.reserve_quota(
            key.id,
            quota=key.daily_token_quota,
            used_today=used_today,
            reserve_tokens=reserve_req,
            today=today,
        )
        if not allowed:
            return _reject(
                ctx,
                trace_id=trace_id,
                span_id=l1_span_id,
                parent_id=parent_id,
                key=key,
                requested_model=requested_model,
                status_code=429,
                message="daily token quota exceeded",
                error_type="rate_limit_error",
                code="quota_exceeded",
                latency_ms=_ms_since(start),
                stream=stream,
            )

        payload = dict(body)
        client_wants_usage = False
        if stream:
            stream_options = body.get("stream_options")
            client_wants_usage = bool(
                isinstance(stream_options, dict) and stream_options.get("include_usage")
            )
            merged_options = dict(stream_options) if isinstance(stream_options, dict) else {}
            merged_options["include_usage"] = True
            payload["stream_options"] = merged_options

        try:
            if stream:
                session = await ctx.router.chat_stream(
                    payload, requested_model, trace_id=trace_id, parent_span_id=l1_span_id
                )
                reservation = reserved
                reserved = 0  # 预扣转交流生成器，在流结束时释放
                return StreamingResponse(
                    _event_stream(
                        ctx,
                        session,
                        key=key,
                        requested_model=requested_model,
                        trace_id=trace_id,
                        start=start,
                        today=today,
                        reservation=reservation,
                        client_wants_usage=client_wants_usage,
                        span_id=l1_span_id,
                        parent_id=parent_id,
                    ),
                    media_type="text/event-stream",
                    headers={
                        "X-Trace-Id": trace_id,
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                    },
                )

            result = await ctx.router.chat(
                payload, requested_model, trace_id=trace_id, parent_span_id=l1_span_id
            )
        except GatewayError as err:
            last_backend = (
                err.backend_errors[-1]["backend"] if err.backend_errors else ""
            )
            latency_ms = _ms_since(start)
            _record_error(
                ctx,
                trace_id=trace_id,
                key=key,
                requested_model=requested_model,
                code=err.code,
                message=err.message,
                latency_ms=latency_ms,
                attempts=err.attempts,
                backend_name=last_backend,
                backend_errors=err.backend_errors,
                stream=stream,
                span_id=l1_span_id,
                parent_id=parent_id,
            )
            return gateway_error_response(err, headers={"X-Trace-Id": trace_id})

        latency_ms = _ms_since(start)
        prompt_tokens, completion_tokens = _usage_from_body(result.response)
        rec = record_usage(
            ctx.store,
            trace_id=trace_id,
            key_id=key.id,
            tenant=key.tenant,
            requested_model=requested_model,
            upstream_model=result.upstream_model,
            backend=result.backend,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            ttft_ms=None,
            status="ok",
            error=None,
            attempts=result.attempts,
            stream=False,
        )
        _trace(
            ctx,
            trace_id=trace_id,
            span_id=l1_span_id,
            parent_id=parent_id,
            model=requested_model,
            input_tokens=prompt_tokens,
            output_tokens=completion_tokens,
            cost_usd=rec.cost_usd,
            latency_ms=latency_ms,
            status="ok",
            attrs={
                "backend": result.backend.name,
                "upstream_model": result.upstream_model,
                "key_id": key.id,
                "tenant": key.tenant,
                "stream": False,
                "ttft_ms": None,
                "attempts": result.attempts,
                "backend_errors": result.backend_errors,
            },
        )
        return JSONResponse(
            content=result.response,
            headers={
                "X-Trace-Id": trace_id,
                "X-Span-Id": l1_span_id,
                "X-Cost-Usd": f"{rec.cost_usd:.8f}",
            },
        )
    finally:
        if reserved:
            ctx.limiter.release_quota(key.id, reserved, today)
