"""OpenAI 兼容入口路由聚合（chat + native），保持 `gateway.api.openai.router` 对外不变。"""

from __future__ import annotations

from fastapi import APIRouter

from gateway.api import chat, native

router = APIRouter()
router.include_router(chat.router)
router.include_router(native.router)
