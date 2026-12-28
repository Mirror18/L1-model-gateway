"""应用工厂：组装依赖、注册路由、/healthz 与统一错误处理。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from contextlib import asynccontextmanager
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from gateway.api import admin, openai, traces
from gateway.api.context import AppContext
from gateway.core.ratelimit import RateLimiter
from gateway.core.router import GatewayError, Router
from gateway.store.postgres import Store


def create_app(
    config,
    *,
    store: Store | None = None,
    client_factory: Callable[..., Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> FastAPI:
    """创建 FastAPI 应用：初始化 schema、seed 后端、注入依赖。

    测试可传 store / client_factory / clock 替换真实 PostgreSQL 与后端客户端。
    """
    owns_store = store is None
    store = store or Store(config.server.database_url, schema=config.server.db_schema)
    store.verify_schema()
    store.seed_backends(config.backends)
    if getattr(config.server, "initial_key", ""):
        from gateway.core.auth import ensure_initial_key
        initial = ensure_initial_key(store, config.server.initial_key)
        if initial is not None:
            import logging
            logging.getLogger(__name__).info(
                "event=init_data component=l1_gateway action=create_initial_api_key key_id=%s tenant=%s first_run=true",
                initial.id, initial.tenant,
            )

    limiter = RateLimiter(
        redis_url=config.server.redis_url,
        rpm_window_s=config.limits.rpm_window_s,
    )
    router_kwargs: dict[str, Any] = {}
    if client_factory is not None:
        router_kwargs["client_factory"] = client_factory
    if clock is not None:
        router_kwargs["clock"] = clock
    router_obj = Router(store, config.routing, **router_kwargs)

    ctx = AppContext(config=config, store=store, limiter=limiter, router=router_obj)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        await ctx.router.aclose()
        limiter.close()
        if owns_store:
            store.close()

    app = FastAPI(title="L1 Model Gateway", version="0.1.0", lifespan=lifespan)
    _root = str(Path(__file__).resolve().parents[3])
    if _root not in sys.path: sys.path.insert(0, _root)
    from platform_bridge.log_config import install_fastapi_trace_middleware
    _traced_app = install_fastapi_trace_middleware(app, layer="L1", service="l1-gateway")
    if _traced_app is not None:
        app = _traced_app


    # 微服务模式（AICODING_CORS_STANDALONE=false）下 CORS 收口到 api-gateway，避免双头
    if os.environ.get("AICODING_CORS_STANDALONE", "true").lower() != "false":
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["X-Trace-Id", "X-Span-Id"],
        )
    app.state.ctx = ctx

    @app.exception_handler(GatewayError)
    async def _gateway_error_handler(request: Request, exc: GatewayError) -> JSONResponse:
        from gateway.api.errors import gateway_error_response

        return gateway_error_response(exc)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(openai.router)
    app.include_router(admin.router)
    app.include_router(traces.router)
    return app
