"""应用上下文：配置、存储、限流器与路由器的组合（注入到 app.state.ctx）。"""
from __future__ import annotations

from dataclasses import dataclass

from gateway.config import GatewayConfig
from gateway.core.ratelimit import RateLimiter
from gateway.core.router import Router
from gateway.store.postgres import Store


@dataclass
class AppContext:
    """单个应用实例持有的全部依赖。"""

    config: GatewayConfig
    store: Store
    limiter: RateLimiter
    router: Router
