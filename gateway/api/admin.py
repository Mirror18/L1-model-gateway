"""管理 API：/admin/keys、/admin/usage、/admin/costs、/admin/backends（CRUD + 探活）、/admin/backend-presets、/admin/traces。"""
from __future__ import annotations

import os as _os, sys as _sys
from pathlib import Path as _Path
_root = str(_Path(__file__).resolve().parents[3])
if _root not in _sys.path: _sys.path.insert(0, _root)
from platform_bridge.audit_client import from_request as _audit_from_request

import secrets
from typing import Any, Literal

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from gateway.api.context import AppContext
from gateway.config import ConfigError, validate_backend
from gateway.core import auth
from gateway.core.router import GatewayError
from gateway.presets import BACKEND_PRESETS
from gateway.store.postgres import BackendRecord

router = APIRouter(prefix="/admin")

GroupBy = Literal["key", "tenant", "model", "backend", "day"]


class KeyCreateRequest(BaseModel):
    """签发 Key 请求体。"""

    tenant: str = Field(min_length=1)
    name: str = ""
    rpm_limit: int = 60
    tpm_limit: int = 0
    daily_token_quota: int = 1_000_000
    daily_cost_budget_usd: float = 0.0


class KeyPatch(BaseModel):
    """PATCH /admin/keys/{id}：启停与限额调整（仅提供需要修改的字段）。"""

    status: Literal["active", "disabled"] | None = None
    rpm_limit: int | None = None
    tpm_limit: int | None = None
    daily_token_quota: int | None = None
    daily_cost_budget_usd: float | None = None


class BackendUpsert(BaseModel):
    """POST /admin/backends 与 PUT /admin/backends(集合) 的后端条目。"""

    name: str
    type: str = "openai"
    base_url: str
    api_key: str = ""
    api_key_env: str = ""
    models: list[str]
    model_map: dict[str, str] = Field(default_factory=dict)
    priority: int = 100
    weight: int = 1
    timeout_s: float = 60.0
    price_input_per_1m_usd: float = 0.0
    price_output_per_1m_usd: float = 0.0
    enabled: bool = True
    context_window: int = 0
    max_output_tokens: int = 0
    model_types: dict[str, str] = Field(default_factory=dict)
    extra_headers: dict[str, str] = Field(default_factory=dict)


class BackendPatch(BaseModel):
    """PATCH /admin/backends/{name}：部分更新（api_key 未提供则保留原值）。"""

    type: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    api_key_env: str | None = None
    models: list[str] | None = None
    model_map: dict[str, str] | None = None
    priority: int | None = None
    weight: int | None = None
    timeout_s: float | None = None
    price_input_per_1m_usd: float | None = None
    price_output_per_1m_usd: float | None = None
    enabled: bool | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    model_types: dict[str, str] | None = None
    extra_headers: dict[str, str] | None = None


def _record_from_upsert(item: BackendUpsert) -> BackendRecord:
    return BackendRecord(
        name=item.name,
        type=item.type,
        base_url=item.base_url,
        api_key=item.api_key,
        api_key_env=item.api_key_env,
        models=list(item.models),
        model_map=dict(item.model_map),
        priority=item.priority,
        weight=item.weight,
        timeout_s=item.timeout_s,
        price_input_per_1m_usd=item.price_input_per_1m_usd,
        price_output_per_1m_usd=item.price_output_per_1m_usd,
        enabled=item.enabled,
        context_window=item.context_window,
        max_output_tokens=item.max_output_tokens,
        model_types=dict(item.model_types),
        extra_headers=dict(item.extra_headers),
    )


def _validate_record(record: BackendRecord) -> None:
    try:
        validate_backend(record.to_config())
    except ConfigError as exc:
        raise GatewayError(
            400,
            str(exc),
            error_type="invalid_request_error",
            code="invalid_backend_config",
        ) from exc


def _backend_item(ctx: AppContext, record: BackendRecord) -> dict[str, Any]:
    health = ctx.router.health_snapshot()
    item = record.public_dict()
    state = health.get(record.name, {"cooldown_remaining_s": 0.0, "failing_count": 0})
    item.update(
        {
            "cooldown_remaining_s": state["cooldown_remaining_s"],
            "failing_count": state["failing_count"],
        }
    )
    return item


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
        tpm_limit=body.tpm_limit,
        daily_token_quota=body.daily_token_quota,
        daily_cost_budget_usd=body.daily_cost_budget_usd,
    )
    payload = record.public_dict()
    payload["key"] = plaintext
    _audit_from_request(request, "l1.key.create", resource=record.id)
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
    _audit_from_request(request, "l1.key.revoke", resource=key_id)
    return JSONResponse(content={"id": key_id, "status": "revoked"})


@router.patch("/keys/{key_id}")
async def patch_key(request: Request, key_id: str, body: KeyPatch) -> Response:
    """启用/禁用 Key 或调整限流、配额与预算。"""
    ctx = _ctx(request)
    require_admin(request)
    record = ctx.store.get_key_by_id(key_id)
    if record is None:
        raise GatewayError(
            404,
            f"key not found: {key_id}",
            error_type="invalid_request_error",
            code="key_not_found",
        )
    if record.status == "revoked":
        raise GatewayError(
            409,
            "revoked key cannot be re-enabled",
            error_type="invalid_request_error",
            code="key_revoked",
        )
    for value in (body.rpm_limit, body.tpm_limit, body.daily_token_quota):
        if value is not None and value < 0:
            raise GatewayError(
                400,
                "limits must be >= 0",
                error_type="invalid_request_error",
                code="invalid_key_limits",
            )
    if body.daily_cost_budget_usd is not None and body.daily_cost_budget_usd < 0:
        raise GatewayError(
            400,
            "daily_cost_budget_usd must be >= 0",
            error_type="invalid_request_error",
            code="invalid_key_limits",
        )
    if body.status is not None:
        ctx.store.update_key_status(key_id, body.status)
    if body.rpm_limit is not None or body.tpm_limit is not None or body.daily_token_quota is not None or body.daily_cost_budget_usd is not None:
        ctx.store.update_key_limits(
            key_id,
            rpm_limit=body.rpm_limit,
            tpm_limit=body.tpm_limit,
            daily_token_quota=body.daily_token_quota,
            daily_cost_budget_usd=body.daily_cost_budget_usd,
        )
    updated = ctx.store.get_key_by_id(key_id)
    return JSONResponse(content=updated.public_dict() if updated else {})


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
        rec = _record_from_upsert(item)
        names.append(rec.name)
        _validate_record(rec)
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


class RoutingPatch(BaseModel):
    """PATCH /admin/routing：在线调整故障转移/冷却策略（运行期内存生效）。"""

    allowed_fails: int | None = None
    fail_window_s: float | None = None
    cooldown_s: float | None = None
    max_attempts: int | None = None


def _routing_payload(ctx: AppContext) -> dict[str, Any]:
    r = ctx.config.routing
    health = ctx.router.health_snapshot()
    enabled = [b for b in ctx.router.backends() if b.enabled]
    return {
        "allowed_fails": r.allowed_fails,
        "fail_window_s": r.fail_window_s,
        "cooldown_s": r.cooldown_s,
        "max_attempts": r.max_attempts,
        "healthy_backends": sorted(
            b.name
            for b in enabled
            if health.get(b.name, {}).get("cooldown_remaining_s", 0.0) <= 0
        ),
        "cooling_backends": sorted(
            b.name
            for b in enabled
            if health.get(b.name, {}).get("cooldown_remaining_s", 0.0) > 0
        ),
    }


@router.get("/routing")
async def get_routing(request: Request) -> Response:
    """查看当前故障转移/冷却/重试策略与渠道健康分组。"""
    require_admin(request)
    return JSONResponse(content=_routing_payload(_ctx(request)))


@router.patch("/routing")
async def patch_routing(request: Request, body: RoutingPatch) -> Response:
    """在线调整故障转移策略（max_attempts / allowed_fails / fail_window_s / cooldown_s）。"""
    ctx = _ctx(request)
    require_admin(request)
    r = ctx.config.routing
    updates = body.model_dump(exclude_none=True)
    if "allowed_fails" in updates and updates["allowed_fails"] <= 0:
        raise GatewayError(400, "allowed_fails must be > 0", code="invalid_routing_config")
    if "max_attempts" in updates and updates["max_attempts"] < 1:
        raise GatewayError(400, "max_attempts must be >= 1", code="invalid_routing_config")
    for key in ("fail_window_s", "cooldown_s"):
        if key in updates and updates[key] <= 0:
            raise GatewayError(400, f"{key} must be > 0", code="invalid_routing_config")
    for key, value in updates.items():
        setattr(r, key, value)
    return JSONResponse(content=_routing_payload(ctx))


@router.get("/backend-presets")
async def get_backend_presets(request: Request) -> Response:
    """内置渠道模板（OpenAI / Anthropic / Gemini / DeepSeek / 中转 / 本地 L0）。"""
    require_admin(request)
    return JSONResponse(content={"presets": BACKEND_PRESETS})


@router.post("/backends", status_code=201)
async def create_backend(request: Request, body: BackendUpsert) -> Response:
    """动态新增上游渠道，并热重载路由池。"""
    ctx = _ctx(request)
    require_admin(request)
    record = _record_from_upsert(body)
    _validate_record(record)
    if not ctx.store.create_backend(record):
        raise GatewayError(
            409,
            f"backend already exists: {record.name}",
            error_type="invalid_request_error",
            code="backend_exists",
        )
    ctx.router.refresh()
    return JSONResponse(status_code=201, content=_backend_item(ctx, record))


@router.patch("/backends/{name}")
async def patch_backend(request: Request, name: str, body: BackendPatch) -> Response:
    """部分更新渠道参数或启用/禁用；写入 DB 后原子热重载路由池。"""
    ctx = _ctx(request)
    require_admin(request)
    existing = ctx.store.get_backend(name)
    if existing is None:
        raise GatewayError(
            404,
            f"backend not found: {name}",
            error_type="invalid_request_error",
            code="backend_not_found",
        )
    data = existing.__dict__.copy()
    for field_name in (
        "type",
        "base_url",
        "api_key",
        "api_key_env",
        "models",
        "model_map",
        "priority",
        "weight",
        "timeout_s",
        "price_input_per_1m_usd",
        "price_output_per_1m_usd",
        "enabled",
        "context_window",
        "max_output_tokens",
        "model_types",
        "extra_headers",
    ):
        value = getattr(body, field_name)
        if value is not None:
            data[field_name] = list(value) if isinstance(value, list) else (
                dict(value) if isinstance(value, dict) else value
            )
    record = BackendRecord(**data)
    _validate_record(record)
    if not ctx.store.update_backend(record):
        raise GatewayError(
            404,
            f"backend not found: {name}",
            error_type="invalid_request_error",
            code="backend_not_found",
        )
    ctx.router.refresh()
    updated = ctx.store.get_backend(name) or record
    return JSONResponse(content=_backend_item(ctx, updated))


@router.delete("/backends/{name}")
async def delete_backend(request: Request, name: str) -> Response:
    """移除上游渠道并热重载路由池。"""
    ctx = _ctx(request)
    require_admin(request)
    if not ctx.store.delete_backend(name):
        raise GatewayError(
            404,
            f"backend not found: {name}",
            error_type="invalid_request_error",
            code="backend_not_found",
        )
    ctx.router.refresh()
    return JSONResponse(content={"name": name, "deleted": True})


@router.post("/backends/{name}/test")
async def test_backend(request: Request, name: str) -> Response:
    """连通性即时探测：向上游发起轻量请求，返回延迟毫秒数与可用模型。"""
    ctx = _ctx(request)
    require_admin(request)
    record = ctx.store.get_backend(name)
    if record is None:
        raise GatewayError(
            404,
            f"backend not found: {name}",
            error_type="invalid_request_error",
            code="backend_not_found",
        )
    result = await ctx.router.probe_backend(record)
    return JSONResponse(content={"name": name, **result})
