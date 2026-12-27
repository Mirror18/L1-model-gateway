"""全链路 Trace 管理 API：/admin/traces 流式倒序查询与 /admin/traces/{trace_id}/tree Span 树重组。"""
from __future__ import annotations

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from gateway.api.admin import _ctx, require_admin
from gateway.core.router import GatewayError
from gateway.trace_query import build_span_tree, query_trace_events

router = APIRouter(prefix="/admin/traces")


@router.get("")
async def list_traces(
    request: Request,
    limit: int = Query(default=50, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    trace_id: str | None = None,
    layer: str | None = None,
    status: str | None = None,
    kind: str | None = None,
) -> JSONResponse:
    """流式倒序读取 `$AICODING_TRACE_DIR/*.jsonl`，支持 trace_id/layer/status/kind 过滤与分页。"""
    require_admin(request)
    ctx = _ctx(request)
    result = query_trace_events(
        ctx.config.server.trace_dir,
        limit=limit,
        offset=offset,
        trace_id=trace_id,
        layer=layer,
        status=status,
        kind=kind,
    )
    return JSONResponse(content=result)


@router.get("/{trace_id}/tree")
async def get_trace_tree(request: Request, trace_id: str) -> JSONResponse:
    """按 span_id / parent_id 将该 trace 的扁平事件重组为 Span 调用拓扑树（甘特瀑布流数据源）。"""
    require_admin(request)
    ctx = _ctx(request)
    result = build_span_tree(ctx.config.server.trace_dir, trace_id)
    if result is None:
        raise GatewayError(
            404,
            f"trace not found: {trace_id}",
            error_type="not_found",
            code="trace_not_found",
        )
    return JSONResponse(content=result)
