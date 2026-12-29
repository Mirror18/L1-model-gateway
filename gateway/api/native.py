"""OpenAI 兼容原生端点：/v1/models、/v1/count_tokens、/v1/embeddings、/v1/rerank。"""

from __future__ import annotations

import logging
import time
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from gateway.api._common import (
    _ctx,
    _ms_since,
    _record_error,
    _reject,
    _trace,
    _usage_from_body,
)
from gateway.api.errors import error_response, gateway_error_response
from gateway.api.trace import generate_span_id, generate_trace_id
from gateway.core import auth
from gateway.core.capabilities import candidates_by_kind, models_payload
from gateway.core.router import GatewayError
from gateway.core.usage import record_usage
from gateway.store.postgres import utc_day_start_iso

logger = logging.getLogger(__name__)
router = APIRouter()




@router.get("/v1/models")
async def list_models(request: Request) -> Response:
    """聚合所有 enabled 后端的对外模型（带 type / context_length / max_output_tokens）。"""
    ctx = _ctx(request)
    key = auth.verify_key(ctx.store, auth.parse_bearer(request.headers.get("authorization")), jwt_secret=ctx.config.server.jwt_secret)
    if key is None:
        return error_response(
            401,
            "invalid or missing API key",
            error_type="authentication_error",
            code="invalid_api_key",
        )
    return JSONResponse(
        content={
            "object": "list",
            "data": models_payload(ctx.router.backends()),
        }
    )


@router.post("/v1/count_tokens")
async def count_tokens(request: Request) -> Response:
    """按模型口径估算 token 数：{model, input} -> {input_tokens}。

    优先转发到后端的 /count_tokens；后端不支持时用本地字符估算（约 4 字符/token）
    并在响应中标注 estimated=true，同时打 warning 日志（不做静默兜底）。
    """
    ctx = _ctx(request)
    trace_id = request.headers.get("x-trace-id") or getattr(request.state, "trace_id", None) or generate_trace_id()
    key = auth.verify_key(ctx.store, auth.parse_bearer(request.headers.get("authorization")), jwt_secret=ctx.config.server.jwt_secret)
    if key is None:
        return error_response(
            401,
            "invalid or missing API key",
            error_type="authentication_error",
            code="invalid_api_key",
            headers={"X-Trace-Id": trace_id},
        )
    body = await request.json()
    if not isinstance(body, dict) or not body.get("model"):
        return error_response(
            400,
            "invalid request body: 'model' (string) is required",
            error_type="invalid_request_error",
            code="invalid_request",
            headers={"X-Trace-Id": trace_id},
        )
    model = str(body["model"])
    raw_input = body.get("input", "")
    texts = [raw_input] if isinstance(raw_input, str) else [str(x) for x in (raw_input or [])]
    candidates = candidates_by_kind(ctx.router.backends(), model, "chat") or ctx.router.candidates(model)
    if not candidates:
        return error_response(
            404,
            f"model not found: {model}",
            error_type="invalid_request_error",
            code="model_not_found",
            headers={"X-Trace-Id": trace_id},
        )
    try:
        result = await ctx.router.post_json(
            "/count_tokens",
            {"model": model, "input": texts},
            model,
            candidates=candidates,
            trace_id=trace_id,
            parent_span_id=generate_span_id(),
        )
        payload = dict(result.response)
        payload.setdefault("model", model)
        payload.setdefault("estimated", False)
        return JSONResponse(content=payload, headers={"X-Trace-Id": trace_id})
    except GatewayError as err:
        # 上游不支持 /count_tokens（404）时用字符估算并显式标注
        if err.status_code == 404:
            import logging

            logger = logging.getLogger(__name__)
            chars = sum(len(t) for t in texts)
            logger.warning(
                "degrade event=degrade component=count_tokens reason=upstream_unsupported "
                "fallback=char_estimate trace_id=%s model=%s",
                trace_id,
                model,
            )
            return JSONResponse(
                content={
                    "model": model,
                    "input_tokens": max(1, (chars + 3) // 4) if chars else 0,
                    "estimated": True,
                    "degraded": [
                        {"component": "count_tokens", "reason": "upstream_unsupported", "fallback": "char_estimate"}
                    ],
                },
                headers={"X-Trace-Id": trace_id},
            )
        return gateway_error_response(err, headers={"X-Trace-Id": trace_id})


async def _relay_json_endpoint(
    request: Request,
    *,
    path: str,
    kind: str,
    required_field: str,
) -> Response:
    """embeddings / rerank 共用转发器：鉴权 → 按 kind 选候选 → 记账 → Trace → 返回。"""
    ctx = _ctx(request)
    trace_id = request.headers.get("x-trace-id") or getattr(request.state, "trace_id", None) or generate_trace_id()
    parent_id = request.headers.get("x-parent-span-id")
    l1_span_id = generate_span_id()
    request.state.span_id = l1_span_id
    start = time.perf_counter()

    key = auth.verify_key(ctx.store, auth.parse_bearer(request.headers.get("authorization")), jwt_secret=ctx.config.server.jwt_secret)
    if key is None:
        return error_response(
            401,
            "invalid or missing API key",
            error_type="authentication_error",
            code="invalid_api_key",
            headers={"X-Trace-Id": trace_id},
        )
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = None
    if (
        not isinstance(body, dict)
        or not isinstance(body.get("model"), str)
        or not body.get("model")
        or required_field not in body
    ):
        return error_response(
            400,
            f"invalid request body: 'model' (string) and '{required_field}' are required",
            error_type="invalid_request_error",
            code="invalid_request",
            headers={"X-Trace-Id": trace_id},
        )
    model = body["model"]

    try:
        allowed, retry_after = ctx.limiter.check_rpm(key.id, key.rpm_limit)
    except RateLimitUnavailableError as exc:
        logger.error("%s", exc)
        return _reject(
            ctx,
            trace_id=trace_id,
            span_id=l1_span_id,
            parent_id=parent_id,
            key=key,
            requested_model=model,
            status_code=503,
            message="rate limiter unavailable",
            error_type="server_error",
            code="dependency_unavailable",
            latency_ms=_ms_since(start),
        )
    if not allowed:
        return _reject(
            ctx,
            trace_id=trace_id,
            span_id=l1_span_id,
            parent_id=parent_id,
            key=key,
            requested_model=model,
            status_code=429,
            message="rate limit exceeded: too many requests per minute",
            error_type="rate_limit_error",
            code="rate_limit_exceeded",
            latency_ms=_ms_since(start),
            headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
        )

    candidates = candidates_by_kind(ctx.router.backends(), model, kind)
    if not candidates:
        return error_response(
            404,
            f"model not found: {model}",
            error_type="invalid_request_error",
            code="model_not_found",
            headers={"X-Trace-Id": trace_id},
        )

    try:
        result = await ctx.router.post_json(
            path,
            dict(body),
            model,
            kind=kind,
            candidates=candidates,
            trace_id=trace_id,
            parent_span_id=l1_span_id,
        )
    except GatewayError as err:
        last_backend = err.backend_errors[-1]["backend"] if err.backend_errors else ""
        _record_error(
            ctx,
            trace_id=trace_id,
            key=key,
            requested_model=model,
            code=err.code,
            message=err.message,
            latency_ms=_ms_since(start),
            attempts=err.attempts,
            backend_name=last_backend,
            backend_errors=err.backend_errors,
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
        requested_model=model,
        upstream_model=result.upstream_model,
        backend=result.backend,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=latency_ms,
        status="ok",
        attempts=result.attempts,
        endpoint=kind,
    )
    _trace(
        ctx,
        trace_id=trace_id,
        span_id=l1_span_id,
        parent_id=parent_id,
        model=model,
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
            "endpoint": kind,
            "attempts": result.attempts,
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


@router.post("/v1/embeddings")
async def embeddings(request: Request) -> Response:
    """嵌入生成：{model, input} → OpenAI 兼容 embeddings 响应。"""
    return await _relay_json_endpoint(
        request, path="/embeddings", kind="embedding", required_field="input"
    )


@router.post("/v1/rerank")
async def rerank(request: Request) -> Response:
    """重排：{model, query, documents, top_n?} → {results:[{index, relevance_score}]}。"""
    return await _relay_json_endpoint(
        request, path="/rerank", kind="rerank", required_field="documents"
    )
