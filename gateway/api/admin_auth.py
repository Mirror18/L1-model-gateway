"""管理面鉴权辅助：admin token 校验或 loopback 限制。"""

from __future__ import annotations

import secrets

from fastapi import Request

from gateway.api.context import AppContext
from gateway.core import auth
from gateway.core.router import GatewayError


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

