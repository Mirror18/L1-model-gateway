"""L1 存储记录模型与时间/列映射常量（边界数据类）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from gateway.config import BackendConfig

DEFAULT_DATABASE_URL = "postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"
DEFAULT_DB_SCHEMA = "l1"


def utc_now_iso() -> str:
    """当前 UTC 时间，格式 YYYY-MM-DDTHH:MM:SSZ。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_day_start_iso(day: str | None = None) -> str:
    """返回某 UTC 自然日 00:00:00Z 的 ISO 时间字符串；day 形如 YYYY-MM-DD，缺省为今天。"""
    if day is None:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return f"{day}T00:00:00Z"


@dataclass
class ApiKeyRecord:
    """API Key 记录（仅存哈希，不存明文）。"""

    id: str
    key_hash: str
    prefix: str
    tenant: str
    name: str = ""
    rpm_limit: int = 60
    tpm_limit: int = 0
    daily_token_quota: int = 1_000_000
    daily_cost_budget_usd: float = 0.0
    status: str = "active"
    created_at: str = ""
    revoked_at: str | None = None

    def public_dict(self) -> dict[str, Any]:
        """管理面输出：绝不包含 key_hash。"""
        return {
            "id": self.id,
            "prefix": self.prefix,
            "tenant": self.tenant,
            "name": self.name,
            "rpm_limit": self.rpm_limit,
            "tpm_limit": self.tpm_limit,
            "daily_token_quota": self.daily_token_quota,
            "daily_cost_budget_usd": self.daily_cost_budget_usd,
            "status": self.status,
            "created_at": self.created_at,
            "revoked_at": self.revoked_at,
        }


@dataclass
class BackendRecord:
    """持久化的后端配置（运行态 DB 为真相源）。"""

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
    context_window: int = 0
    max_output_tokens: int = 0
    model_types: dict[str, str] = field(default_factory=dict)
    extra_headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_config(cls, b: BackendConfig) -> "BackendRecord":
        """由 BackendConfig 构造。"""
        return cls(
            name=b.name,
            type=b.type,
            base_url=b.base_url,
            api_key=b.api_key,
            api_key_env=b.api_key_env,
            models=list(b.models),
            model_map=dict(b.model_map),
            priority=b.priority,
            weight=b.weight,
            timeout_s=b.timeout_s,
            price_input_per_1m_usd=b.price_input_per_1m_usd,
            price_output_per_1m_usd=b.price_output_per_1m_usd,
            enabled=b.enabled,
            context_window=b.context_window,
            max_output_tokens=b.max_output_tokens,
            model_types=dict(b.model_types),
            extra_headers=dict(getattr(b, "extra_headers", {}) or {}),
        )

    def to_config(self) -> BackendConfig:
        """转回 BackendConfig 以便复用配置校验。"""
        return BackendConfig(
            name=self.name,
            type=self.type,
            base_url=self.base_url,
            api_key=self.api_key,
            api_key_env=self.api_key_env,
            models=list(self.models),
            model_map=dict(self.model_map),
            priority=self.priority,
            weight=self.weight,
            timeout_s=self.timeout_s,
            price_input_per_1m_usd=self.price_input_per_1m_usd,
            price_output_per_1m_usd=self.price_output_per_1m_usd,
            enabled=self.enabled,
            context_window=self.context_window,
            max_output_tokens=self.max_output_tokens,
            model_types=dict(self.model_types),
        )

    def resolved_api_key(self) -> str:
        """优先环境变量，其次显式 api_key。"""
        if self.api_key_env:
            return os.environ.get(self.api_key_env, "")
        return self.api_key

    def public_dict(self) -> dict[str, Any]:
        """管理面输出：不返回明文 api_key，仅说明是否已配置。"""
        return {
            "name": self.name,
            "type": self.type,
            "base_url": self.base_url,
            "api_key_env": self.api_key_env,
            "has_api_key": bool(self.resolved_api_key()),
            "models": list(self.models),
            "model_map": dict(self.model_map),
            "priority": self.priority,
            "weight": self.weight,
            "timeout_s": self.timeout_s,
            "price_input_per_1m_usd": self.price_input_per_1m_usd,
            "price_output_per_1m_usd": self.price_output_per_1m_usd,
            "enabled": self.enabled,
            "context_window": self.context_window,
            "max_output_tokens": self.max_output_tokens,
            "model_types": dict(self.model_types),
            "extra_headers": dict(self.extra_headers),
        }


@dataclass
class UsageRecord:
    """单次请求的用量与成本记录（usage 表，只追加）。"""

    ts: str
    trace_id: str
    key_id: str
    tenant: str
    requested_model: str
    upstream_model: str
    backend: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: float = 0.0
    ttft_ms: float | None = None
    status: str = "ok"
    error: str | None = None
    cost_usd: float = 0.0
    attempts: int = 1
    stream: bool = False
    endpoint: str = "chat"
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """输出为普通字典（管理面 JSON 用）。"""
        return {
            "id": self.id,
            "ts": self.ts,
            "trace_id": self.trace_id,
            "key_id": self.key_id,
            "tenant": self.tenant,
            "requested_model": self.requested_model,
            "upstream_model": self.upstream_model,
            "backend": self.backend,
            "endpoint": self.endpoint,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.prompt_tokens + self.completion_tokens,
            "latency_ms": self.latency_ms,
            "ttft_ms": self.ttft_ms,
            "status": self.status,
            "error": self.error,
            "cost_usd": self.cost_usd,
            "attempts": self.attempts,
            "stream": self.stream,
        }


_USAGE_FILTER_COLUMNS = {
    "key_id": "key_id",
    "tenant": "tenant",
    "model": "requested_model",
    "backend": "backend",
    "endpoint": "endpoint",
}

_GROUP_COLUMNS = {
    "key": "key_id",
    "tenant": "tenant",
    "model": "requested_model",
    "backend": "backend",
    "day": "left(ts, 10)",
}
