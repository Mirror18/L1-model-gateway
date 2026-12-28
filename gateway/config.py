"""只读配置：TOML 加载 + 环境变量覆盖 + 基础校验。"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ConfigError(ValueError):
    """配置缺失或非法时抛出。"""


# 渠道协议类型：除 anthropic 外均为 OpenAI 兼容协议（含 Gemini 的 OpenAI 兼容入口）
SUPPORTED_BACKEND_TYPES = (
    "openai",
    "openai_compat",
    "anthropic",
    "gemini",
    "deepseek",
    "l0",
)


def is_openai_compatible_type(backend_type: str) -> bool:
    """该渠道类型是否走 OpenAI 兼容协议。"""
    return backend_type != "anthropic"


def _dotenv_values(path: Path | None = None) -> dict[str, str]:
    """读取层根目录 .env 作为本地兜底默认值（不覆盖已存在的进程环境变量）。"""
    env_file = path or (Path(__file__).resolve().parents[1] / ".env")
    values: dict[str, str] = {}
    if not env_file.is_file():
        return values
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            values[key] = value
    return values


@dataclass
class ServerConfig:
    """HTTP 服务与存储/追踪路径配置。"""

    host: str = "127.0.0.1"
    port: int = 8100
    database_url: str = "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
    db_schema: str = "l1"
    redis_url: str = "redis://127.0.0.1:6379/0"
    trace_dir: str = "./traces"
    admin_token: str = ""
    # 平台 JWT 密钥（与 api-gateway / auth-service 共享）；设置后 /v1/* 数据面兼容平台登录 JWT
    jwt_secret: str = ""
    # 首次运行初始化 API Key（仅 l1.api_keys 为空时写入；后续在 L1 管理面吊销/签发）
    initial_key: str = ""


@dataclass
class LimitsConfig:
    """限流与配额预扣配置。"""

    default_reserve_tokens: int = 512
    rpm_window_s: int = 60


@dataclass
class RoutingConfig:
    """路由回退与冷却配置。"""

    allowed_fails: int = 3
    fail_window_s: int = 60
    cooldown_s: int = 60
    max_attempts: int = 2


@dataclass
class BackendConfig:
    """单个 OpenAI 兼容后端配置。api_key 明文不落库（优先用 api_key_env 引用环境变量）。"""

    name: str
    type: str = "openai"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    models: list[str] = field(default_factory=list)
    model_map: dict[str, str] = field(default_factory=dict)
    priority: int = 100
    weight: int = 1
    timeout_s: float = 60.0
    price_input_per_1m_usd: float = 0.0
    price_output_per_1m_usd: float = 0.0
    enabled: bool = True
    # 模型能力元数据（供 /v1/models 聚合与 L4 上下文预算使用）
    context_window: int = 0
    max_output_tokens: int = 0
    model_types: dict[str, str] = field(default_factory=dict)
    # 额外请求头（如 opencode-go 的 x-opencode-session / x-opencode-client）
    extra_headers: dict[str, str] = field(default_factory=dict)

    def resolved_api_key(self) -> str:
        """返回实际调用使用的密钥：优先环境变量，其次显式 api_key。"""
        if self.api_key_env:
            return os.environ.get(self.api_key_env, "")
        return self.api_key


@dataclass
class GatewayConfig:
    """网关完整只读配置。"""

    server: ServerConfig = field(default_factory=ServerConfig)
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    routing: RoutingConfig = field(default_factory=RoutingConfig)
    backends: list[BackendConfig] = field(default_factory=list)
    source_path: str | None = None

    @classmethod
    def load(cls, path: str | Path | None = None) -> "GatewayConfig":
        """从 TOML 加载配置并应用环境变量覆盖。

        path 解析顺序：参数 > AICODING_GATEWAY_CONFIG > ./gateway.toml（存在才读）。
        显式传入/环境变量指定的文件不存在时抛 ConfigError；默认路径不存在返回默认配置。
        """
        dotenv = _dotenv_values()
        env_path = os.environ.get("AICODING_GATEWAY_CONFIG") or dotenv.get(
            "AICODING_GATEWAY_CONFIG"
        )
        explicit = path is not None or bool(env_path)
        raw_path = Path(path or env_path or "gateway.toml")
        if not raw_path.exists():
            if explicit:
                raise ConfigError(f"配置文件不存在: {raw_path}")
            cfg = cls()
            return cls._with_env(cfg, {**dotenv, **os.environ})
        try:
            with raw_path.open("rb") as f:
                data = tomllib.load(f)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"TOML 解析失败 {raw_path}: {exc}") from exc
        cfg = cls.from_dict(data, source_path=str(raw_path))
        return cls._with_env(cfg)

    @classmethod
    def from_dict(cls, data: dict[str, Any], source_path: str | None = None) -> "GatewayConfig":
        """从已解析的字典构造配置并校验。"""
        server_raw = data.get("server") or {}
        limits_raw = data.get("limits") or {}
        routing_raw = data.get("routing") or {}

        server = ServerConfig(
            host=str(server_raw.get("host", "127.0.0.1")),
            port=int(server_raw.get("port", 8100)),
            database_url=str(
                server_raw.get(
                    "database_url",
                    "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding",
                )
            ),
            db_schema=str(server_raw.get("db_schema", "l1")),
            redis_url=str(server_raw.get("redis_url", "redis://127.0.0.1:6379/0")),
            trace_dir=str(server_raw.get("trace_dir", "./traces")),
            admin_token=str(server_raw.get("admin_token", "")),
            jwt_secret=str(server_raw.get("jwt_secret", "")),
            initial_key=str(server_raw.get("initial_key", "")),
        )
        limits = LimitsConfig(
            default_reserve_tokens=int(limits_raw.get("default_reserve_tokens", 512)),
            rpm_window_s=int(limits_raw.get("rpm_window_s", 60)),
        )
        routing = RoutingConfig(
            allowed_fails=int(routing_raw.get("allowed_fails", 3)),
            fail_window_s=int(routing_raw.get("fail_window_s", 60)),
            cooldown_s=int(routing_raw.get("cooldown_s", 60)),
            max_attempts=int(routing_raw.get("max_attempts", 2)),
        )
        backends: list[BackendConfig] = []
        for item in data.get("backends") or []:
            backends.append(
                BackendConfig(
                    name=str(item.get("name", "")),
                    type=str(item.get("type", "openai")),
                    base_url=str(item.get("base_url", "")),
                    api_key=str(item.get("api_key", "")),
                    api_key_env=str(item.get("api_key_env", "")),
                    models=[str(m) for m in (item.get("models") or [])],
                    model_map={str(k): str(v) for k, v in (item.get("model_map") or {}).items()},
                    priority=int(item.get("priority", 100)),
                    weight=int(item.get("weight", 1)),
                    timeout_s=float(item.get("timeout_s", 60.0)),
                    price_input_per_1m_usd=float(item.get("price_input_per_1m_usd", 0.0)),
                    price_output_per_1m_usd=float(item.get("price_output_per_1m_usd", 0.0)),
                    enabled=bool(item.get("enabled", True)),
                    context_window=int(item.get("context_window", 0)),
                    max_output_tokens=int(item.get("max_output_tokens", 0)),
                    model_types={
                        str(k): str(v) for k, v in (item.get("model_types") or {}).items()
                    },
                )
            )
        cfg = cls(
            server=server,
            limits=limits,
            routing=routing,
            backends=backends,
            source_path=source_path,
        )
        validate_config(cfg)
        return cfg

    @staticmethod
    def _nacos_values() -> dict[str, object]:
        """微服务模式读取 Nacos l1.yaml（未配置 Nacos 返回空字典）。"""
        if not os.environ.get("AICODING_NACOS_SERVER", "").strip():
            return {}
        import sys
        from pathlib import Path as _Path

        _root = str(_Path(__file__).resolve().parents[2])
        if _root not in sys.path:
            sys.path.insert(0, _root)
        from platform_bridge import nacos_config

        return nacos_config.load("l1-gateway")

    @classmethod
    def _with_env(cls, cfg: "GatewayConfig", env: dict[str, str] | None = None) -> "GatewayConfig":
        """应用 AICODING_* 环境变量覆盖（按字段覆盖服务配置）。"""
        values = os.environ if env is None else env
        s = cfg.server
        # 配置中心（Nacos l1.yaml）：env 未显式设置时覆盖 TOML/默认值（优先级 env > Nacos > TOML/default）
        nc = cls._nacos_values()
        if nc:
            def _v(key):
                val = nc.get("aicoding." + key)
                return None if val is None else str(val)
            if _v("server.port") and not values.get("AICODING_GATEWAY_PORT"):
                try: s.port = int(_v("server.port"))
                except ValueError: pass
            if _v("server.db-schema") and not values.get("AICODING_L1_DB_SCHEMA"):
                s.db_schema = _v("server.db-schema")
            if _v("admin-token") and not values.get("AICODING_ADMIN_TOKEN"):
                s.admin_token = _v("admin-token")
            if _v("jwt-secret") and not values.get("AICODING_L1_JWT_SECRET"):
                s.jwt_secret = _v("jwt-secret")
            if _v("database.url") and not (values.get("AICODING_L1_DATABASE_URL") or values.get("AICODING_DATABASE_URL")):
                s.database_url = _v("database.url")
            if _v("redis.url") and not values.get("AICODING_REDIS_URL"):
                s.redis_url = _v("redis.url")
            if _v("initial-key") and not values.get("AICODING_GATEWAY_KEY"):
                s.initial_key = _v("initial-key")
            if _v("limits.default-reserve-tokens"):
                try: cfg.limits.default_reserve_tokens = int(_v("limits.default-reserve-tokens"))
                except ValueError: pass
            if _v("limits.rpm-window-s"):
                try: cfg.limits.rpm_window_s = int(_v("limits.rpm-window-s"))
                except ValueError: pass
            for field, key in (("allowed_fails", "routing.allowed-fails"), ("fail_window_s", "routing.fail-window-s"),
                               ("cooldown_s", "routing.cooldown-s"), ("max_attempts", "routing.max-attempts")):
                if _v(key):
                    try: setattr(cfg.routing, field, int(_v(key)))
                    except ValueError: pass
        if values.get("AICODING_GATEWAY_HOST"):
            s.host = values["AICODING_GATEWAY_HOST"]
        if values.get("AICODING_GATEWAY_PORT"):
            try:
                s.port = int(values["AICODING_GATEWAY_PORT"])
            except ValueError as exc:
                raise ConfigError("AICODING_GATEWAY_PORT 必须是整数") from exc
        # 统一变量 AICODING_DATABASE_URL 作为兜底；层专属变量优先
        db_url = values.get("AICODING_L1_DATABASE_URL") or values.get("AICODING_DATABASE_URL")
        if db_url:
            s.database_url = db_url
        if values.get("AICODING_L1_DB_SCHEMA"):
            s.db_schema = values["AICODING_L1_DB_SCHEMA"]
        if values.get("AICODING_REDIS_URL"):
            s.redis_url = values["AICODING_REDIS_URL"]
        if values.get("AICODING_TRACE_DIR"):
            s.trace_dir = values["AICODING_TRACE_DIR"]
        if values.get("AICODING_ADMIN_TOKEN"):
            s.admin_token = values["AICODING_ADMIN_TOKEN"]
        if values.get("AICODING_L1_JWT_SECRET"):
            s.jwt_secret = values["AICODING_L1_JWT_SECRET"]
        if values.get("AICODING_GATEWAY_KEY"):
            s.initial_key = values["AICODING_GATEWAY_KEY"]
        if "AICODING_BACKEND_EXTRA_HEADERS" in values:
            import json as _json
            try:
                s.extra_headers = _json.loads(values["AICODING_BACKEND_EXTRA_HEADERS"])
            except Exception:
                pass
        validate_config(cfg)
        return cfg


def validate_backend(backend: BackendConfig) -> None:
    """校验单个后端配置，非法抛 ConfigError。"""
    if not backend.name:
        raise ConfigError("后端缺少 name")
    if backend.type not in SUPPORTED_BACKEND_TYPES:
        raise ConfigError(
            f"后端 {backend.name}: 不支持的 type={backend.type!r}，可选 {SUPPORTED_BACKEND_TYPES}"
        )
    if not backend.base_url.startswith(("http://", "https://")):
        raise ConfigError(f"后端 {backend.name}: base_url 必须是 http(s) 地址")
    if not backend.models:
        raise ConfigError(f"后端 {backend.name}: models 不能为空")
    if len(set(backend.models)) != len(backend.models):
        raise ConfigError(f"后端 {backend.name}: models 存在重复项")
    unknown = [k for k in backend.model_map if k not in backend.models]
    if unknown:
        raise ConfigError(f"后端 {backend.name}: model_map 的键必须是 models 子集: {unknown}")
    if backend.timeout_s <= 0:
        raise ConfigError(f"后端 {backend.name}: timeout_s 必须 > 0")
    if backend.priority < 0:
        raise ConfigError(f"后端 {backend.name}: priority 不能为负")
    if backend.weight < 1:
        raise ConfigError(f"后端 {backend.name}: weight 必须 >= 1")
    if backend.price_input_per_1m_usd < 0 or backend.price_output_per_1m_usd < 0:
        raise ConfigError(f"后端 {backend.name}: 单价不能为负")
    if backend.context_window < 0 or backend.max_output_tokens < 0:
        raise ConfigError(f"后端 {backend.name}: context_window / max_output_tokens 不能为负")
    if backend.max_output_tokens and backend.context_window and (
        backend.max_output_tokens > backend.context_window
    ):
        raise ConfigError(f"后端 {backend.name}: max_output_tokens 不能大于 context_window")
    invalid_types = {
        k: v for k, v in backend.model_types.items()
        if v not in ("chat", "embedding", "rerank")
    }
    if invalid_types:
        raise ConfigError(
            f"后端 {backend.name}: model_types 仅支持 chat|embedding|rerank: {invalid_types}"
        )


def validate_config(cfg: GatewayConfig) -> None:
    """校验整体配置，非法抛 ConfigError。"""
    if not cfg.server.database_url.startswith(("postgresql://", "postgres://")):
        raise ConfigError(f"database_url 必须是 PostgreSQL 连接串: {cfg.server.database_url!r}")
    if not cfg.server.db_schema or not cfg.server.db_schema.replace("_", "").isalnum():
        raise ConfigError(f"db_schema 非法: {cfg.server.db_schema!r}")
    if not cfg.server.redis_url.startswith(("redis://", "rediss://")):
        raise ConfigError(f"redis_url 必须是 redis:// 连接串: {cfg.server.redis_url!r}")
    if not (0 < cfg.server.port < 65536):
        raise ConfigError(f"非法端口: {cfg.server.port}")
    if cfg.limits.default_reserve_tokens <= 0:
        raise ConfigError("limits.default_reserve_tokens 必须 > 0")
    if cfg.limits.rpm_window_s <= 0:
        raise ConfigError("limits.rpm_window_s 必须 > 0")
    if cfg.routing.allowed_fails <= 0:
        raise ConfigError("routing.allowed_fails 必须 > 0")
    if cfg.routing.fail_window_s <= 0 or cfg.routing.cooldown_s <= 0:
        raise ConfigError("routing.fail_window_s / cooldown_s 必须 > 0")
    if cfg.routing.max_attempts < 1:
        raise ConfigError("routing.max_attempts 必须 >= 1")
    names = [b.name for b in cfg.backends]
    if len(set(names)) != len(names):
        raise ConfigError(f"后端名称重复: {names}")
    for b in cfg.backends:
        validate_backend(b)
