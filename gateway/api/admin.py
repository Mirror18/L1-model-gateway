"""管理 API：/admin/keys、/admin/usage、/admin/costs、/admin/backends。"""
from __future__ import annotations

import secrets
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from gateway.api.context import AppContext
from gateway.config import ConfigError, validate_backend
from gateway.core import auth
from gateway.core.router import GatewayError
from gateway.store.postgres import BackendRecord

router = APIRouter(prefix="/admin")

GroupBy = Literal["key", "tenant", "model", "backend", "day"]


class KeyCreateRequest(BaseModel):
    """签发 Key 请求体。"""

    tenant: str = Field(min_length=1)
    name: str = ""
    rpm_limit: int = 60
    daily_token_quota: int = 1_000_000


class BackendUpsert(BaseModel):
    """PUT /admin/backends 的单个后端条目。"""

    name: str
    type: str = "openai"
    base_url: str
    api_key: str = ""
    api_key_env: str = ""
    models: list[str]
    model_map: dict[str, str] = Field(default_factory=dict)
    priority: int = 100
    timeout_s: float = 60.0
    price_input_per_1m_usd: float = 0.0
    price_output_per_1m_usd: float = 0.0
    enabled: bool = True


def _ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def require_admin(request: Request) -> None:
    """管理面鉴权：设置 admin_token 时必须匹配；未设置时仅允许 loopback。"""
    ctx = _ctx(request)
    expected = ctx.config.server.admin_token
    token = auth.parse_bearer(request.headers.get("authorization"))
    if expected:
        if not token or not secrets.compare_digest(token, expected):
            raise GatewayError(
                401,
                "invalid or missing admin token",
                error_type="authentication_error",
                code="admin_unauthorized",
            )
        return
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1"):
        raise GatewayError(
            403,
            "admin token is not configured; /admin/* only allowed from loopback",
            error_type="permission_error",
            code="admin_token_required",
        )


def _backends_payload(ctx: AppContext) -> dict[str, Any]:
    health = ctx.router.health_snapshot()
    out = []
    for b in ctx.router.backends():
        item = b.public_dict()
        state = health.get(b.name, {"cooldown_remaining_s": 0.0, "failing_count": 0})
        item.update(
            {
                "cooldown_remaining_s": state["cooldown_remaining_s"],
                "failing_count": state["failing_count"],
            }
        )
        out.append(item)
    return {"backends": out}


@router.post("/keys", status_code=201)
async def create_key(request: Request, body: KeyCreateRequest) -> Response:
    """签发 Key，明文只在此响应中出现一次。"""
    ctx = _ctx(request)
    require_admin(request)
    record, plaintext = auth.issue_key(
        ctx.store,
        tenant=body.tenant,
        name=body.name,
        rpm_limit=body.rpm_limit,
        daily_token_quota=body.daily_token_quota,
    )
    payload = record.public_dict()
    payload["key"] = plaintext
    return JSONResponse(status_code=201, content=payload)


@router.get("/keys")
async def list_keys(request: Request, tenant: str | None = None) -> Response:
    """列出 Key（不含明文与哈希）。"""
    ctx = _ctx(request)
    require_admin(request)
    keys = [k.public_dict() for k in ctx.store.list_keys(tenant=tenant)]
    return JSONResponse(content={"keys": keys})


@router.delete("/keys/{key_id}")
async def revoke_key(request: Request, key_id: str) -> Response:
    """吊销 Key（立即生效）。"""
    ctx = _ctx(request)
    require_admin(request)
    if not auth.revoke_key(ctx.store, key_id):
        raise GatewayError(
            404,
            f"key not found: {key_id}",
            error_type="invalid_request_error",
            code="key_not_found",
        )
    return JSONResponse(content={"id": key_id, "status": "revoked"})


def _usage_filters(
    key_id: str | None,
    tenant: str | None,
    model: str | None,
    backend: str | None,
    since: str | None,
    until: str | None,
) -> dict[str, Any]:
    return {
        "key_id": key_id,
        "tenant": tenant,
        "model": model,
        "backend": backend,
        "since": since,
        "until": until,
    }


@router.get("/usage")
async def get_usage(
    request: Request,
    key_id: str | None = None,
    tenant: str | None = None,
    model: str | None = None,
    backend: str | None = None,
    since: str | None = None,
    until: str | None = None,
    group_by: GroupBy | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> Response:
    """查询用量：不带 group_by 返回明细，带 group_by 返回聚合。"""
    ctx = _ctx(request)
    require_admin(request)
    filters = _usage_filters(key_id, tenant, model, backend, since, until)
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


@router.get("/backends")
async def get_backends(request: Request) -> Response:
    """列出后端配置（含内存冷却状态，不含明文密钥）。"""
    require_admin(request)
    return JSONResponse(content=_backends_payload(_ctx(request)))


@router.put("/backends")
async def put_backends(request: Request, body: list[BackendUpsert]) -> Response:
    """用请求体列表原子替换全部后端配置，并刷新路由客户端。"""
    ctx = _ctx(request)
    require_admin(request)
    records: list[BackendRecord] = []
    names: list[str] = []
    for item in body:
        rec = BackendRecord(
            name=item.name,
            type=item.type,
            base_url=item.base_url,
            api_key=item.api_key,
            api_key_env=item.api_key_env,
            models=list(item.models),
            model_map=dict(item.model_map),
            priority=item.priority,
            timeout_s=item.timeout_s,
            price_input_per_1m_usd=item.price_input_per_1m_usd,
            price_output_per_1m_usd=item.price_output_per_1m_usd,
            enabled=item.enabled,
        )
        names.append(rec.name)
        try:
            validate_backend(rec.to_config())
        except ConfigError as exc:
            raise GatewayError(
                400,
                str(exc),
                error_type="invalid_request_error",
                code="invalid_backend_config",
            ) from exc
        records.append(rec)
    if len(set(names)) != len(names):
        raise GatewayError(
            400,
            f"duplicate backend names: {names}",
            error_type="invalid_request_error",
            code="invalid_backend_config",
        )
    ctx.store.replace_backends(records)
    ctx.router.refresh()
    return JSONResponse(content=_backends_payload(ctx))
