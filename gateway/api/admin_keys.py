"""管理 API · API Key 资产：签发、列表、吊销、启停与限额调整。"""

from __future__ import annotations

import os as _os
import sys as _sys
from pathlib import Path as _Path

_root = str(_Path(__file__).resolve().parents[3])
if _root not in _sys.path:
    _sys.path.insert(0, _root)
from platform_bridge.audit_client import from_request as _audit_from_request

import secrets
from typing import Literal

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from gateway.api.admin_auth import _ctx, require_admin
from gateway.core import auth
from gateway.core.router import GatewayError

router = APIRouter(prefix="/admin")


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

