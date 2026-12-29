"""管理 API · 用量与成本查询（明细 / 聚合）。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse

from gateway.api.admin_auth import _ctx, require_admin

router = APIRouter(prefix="/admin")

GroupBy = Literal["key", "tenant", "model", "backend", "day"]


def _usage_filters(
    key_id: str | None,
    tenant: str | None,
    model: str | None,
    backend: str | None,
    since: str | None,
    until: str | None,
    endpoint: str | None = None,
) -> dict[str, Any]:
    return {
        "key_id": key_id,
        "tenant": tenant,
        "model": model,
        "backend": backend,
        "since": since,
        "until": until,
        "endpoint": endpoint,
    }


@router.get("/usage")
async def get_usage(
    request: Request,
    key_id: str | None = None,
    tenant: str | None = None,
    model: str | None = None,
    backend: str | None = None,
    endpoint: str | None = None,
    since: str | None = None,
    until: str | None = None,
    group_by: GroupBy | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> Response:
    """查询用量：不带 group_by 返回明细，带 group_by 返回聚合。"""
    ctx = _ctx(request)
    require_admin(request)
    filters = _usage_filters(key_id, tenant, model, backend, since, until, endpoint)
    summary = ctx.store.usage_summary(**filters)
    if group_by:
        rows = ctx.store.aggregate_usage(group_by=group_by, **filters)
        return JSONResponse(
            content={"group_by": group_by, "summary": summary, "rows": rows}
        )
    items = [
        r.to_dict()
        for r in ctx.store.query_usage(**filters, limit=limit, offset=offset)
    ]
    return JSONResponse(content={"summary": summary, "items": items})


@router.get("/costs")
async def get_costs(
    request: Request,
    key_id: str | None = None,
    tenant: str | None = None,
    model: str | None = None,
    backend: str | None = None,
    since: str | None = None,
    until: str | None = None,
    group_by: GroupBy = "day",
) -> Response:
    """查询成本聚合。"""
    ctx = _ctx(request)
    require_admin(request)
    filters = _usage_filters(key_id, tenant, model, backend, since, until)
    summary = ctx.store.usage_summary(**filters)
    rows = ctx.store.aggregate_usage(group_by=group_by, **filters)
    return JSONResponse(
        content={
            "group_by": group_by,
            "total_cost_usd": summary["cost_usd"],
            "summary": summary,
            "rows": rows,
        }
    )

