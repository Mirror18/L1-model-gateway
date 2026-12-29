"""管理 API 路由聚合：按资源拆分为 auth/keys/usage/backends 子模块。"""

from __future__ import annotations

from fastapi import APIRouter

from gateway.api.admin_auth import _ctx, require_admin
from gateway.api.admin_backends import router as backends_router
from gateway.api.admin_keys import router as keys_router
from gateway.api.admin_usage import router as usage_router

router = APIRouter()
router.include_router(keys_router)
router.include_router(usage_router)
router.include_router(backends_router)

__all__ = ["router", "_ctx", "require_admin"]
