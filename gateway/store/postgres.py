"""PostgreSQL 持久化：api_keys / backends / usage 三张表（schema 由 Flyway 管理）。"""
from __future__ import annotations

import os
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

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


class Store:
    """PostgreSQL 存储门面：连接池 + schema 由 Flyway 迁移管理。"""

    _instances: "weakref.WeakSet[Store]" = weakref.WeakSet()

    def __init__(
        self,
        database_url: str | None = None,
        *,
        schema: str | None = None,
        min_size: int = 1,
        max_size: int = 8,
    ) -> None:
        self.database_url = (
            database_url
            or os.environ.get("AICODING_L1_DATABASE_URL")
            or os.environ.get("AICODING_DATABASE_URL")
            or DEFAULT_DATABASE_URL
        )
        self.schema = schema or os.environ.get("AICODING_L1_DB_SCHEMA", DEFAULT_DB_SCHEMA)
        self._pool = ConnectionPool(
            conninfo=self.database_url,
            min_size=min_size,
            max_size=max_size,
            kwargs={
                "options": f"-c search_path={self.schema},public",
                "row_factory": dict_row,
            },
            open=True,
        )
        self._pool.wait()
        Store._instances.add(self)

    def close(self) -> None:
        """关闭连接池（幂等）。"""
        pool = getattr(self, "_pool", None)
        if pool is not None:
            pool.close()
            self._pool = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def verify_schema(self) -> None:
        """确认 schema 已由 Flyway 初始化；未迁移时给出明确错误。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                """SELECT to_regclass(%s) AS api_keys,
                          to_regclass(%s) AS backends,
                          to_regclass(%s) AS usage""",
                (
                    f"{self.schema}.api_keys",
                    f"{self.schema}.backends",
                    f"{self.schema}.usage",
                ),
            ).fetchone()
        if not row or any(row.get(name) is None for name in ("api_keys", "backends", "usage")):
            raise RuntimeError(
                f"schema {self.schema!r} 尚未迁移，请先执行 ./scripts/db-migrate.sh"
            )

    # ------------------------------------------------------------------ backends
    # 存储真相源为关系表：l1.backends（连接参数）+ l1.backend_models（模型明细与别名）
    # + l1.backend_headers（专有请求头）。BackendRecord 的 models/model_map/model_types/
    # extra_headers 仅是边界聚合视图，读写时双向映射（不再存在 JSONB 列）。

    @staticmethod
    def _write_backend_children(conn: Any, rec: BackendRecord) -> None:
        """写入某后端的模型明细与请求头子表（先清后插，幂等）。"""
        conn.execute("DELETE FROM backend_models WHERE backend_name = %s", (rec.name,))
        conn.execute("DELETE FROM backend_headers WHERE backend_name = %s", (rec.name,))
        for model in rec.models:
            alias = model if model in rec.model_map else None
            upstream = rec.model_map.get(model, model)
            model_type = rec.model_types.get(model, "chat")
            conn.execute(
                """INSERT INTO backend_models
                   (backend_name, model_name, alias_name, model_type,
                    context_window, max_output_tokens, is_active)
                   VALUES (%s, %s, %s, %s, %s, %s, TRUE)
                   ON CONFLICT (backend_name, model_name) DO UPDATE SET
                        alias_name = EXCLUDED.alias_name,
                        model_type = EXCLUDED.model_type,
                        context_window = EXCLUDED.context_window,
                        max_output_tokens = EXCLUDED.max_output_tokens,
                        is_active = TRUE""",
                (
                    rec.name,
                    upstream,
                    alias,
                    model_type,
                    int(rec.context_window or 0),
                    int(rec.max_output_tokens or 0),
                ),
            )
        for header_name, header_value in rec.extra_headers.items():
            conn.execute(
                """INSERT INTO backend_headers (backend_name, header_name, header_value)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (backend_name, header_name) DO UPDATE SET
                        header_value = EXCLUDED.header_value""",
                (rec.name, str(header_name), str(header_value)),
            )

    def _assemble_backend(self, conn: Any, row: dict[str, Any]) -> BackendRecord:
        """由主表行 + 子表行组装 BackendRecord（边界视图）。"""
        name = row["name"]
        model_rows = conn.execute(
            """SELECT model_name, alias_name, model_type
               FROM backend_models WHERE backend_name = %s AND is_active = TRUE
               ORDER BY id""",
            (name,),
        ).fetchall()
        models: list[str] = []
        model_map: dict[str, str] = {}
        model_types: dict[str, str] = {}
        for mr in model_rows:
            public = mr["alias_name"] or mr["model_name"]
            models.append(public)
            if mr["alias_name"]:
                model_map[mr["alias_name"]] = mr["model_name"]
            model_types[public] = mr["model_type"] or "chat"
        header_rows = conn.execute(
            "SELECT header_name, header_value FROM backend_headers WHERE backend_name = %s",
            (name,),
        ).fetchall()
        extra_headers = {h["header_name"]: h["header_value"] for h in header_rows}
        return BackendRecord(
            name=name,
            type=row["type"],
            base_url=row["base_url"],
            api_key=row["api_key"],
            api_key_env=row["api_key_env"],
            models=models,
            model_map=model_map,
            priority=row["priority"],
            weight=row.get("weight", 1),
            timeout_s=row["timeout_s"],
            price_input_per_1m_usd=row["price_input_per_1m_usd"],
            price_output_per_1m_usd=row["price_output_per_1m_usd"],
            enabled=bool(row["enabled"]),
            context_window=int(row.get("context_window") or 0),
            max_output_tokens=int(row.get("max_output_tokens") or 0),
            model_types=model_types,
            extra_headers=extra_headers,
        )

    @staticmethod
    def _insert_backend_row(conn: Any, rec: BackendRecord) -> int:
        cur = conn.execute(
            """INSERT INTO backends
               (name, type, base_url, api_key, api_key_env,
                priority, weight, timeout_s, price_input_per_1m_usd,
                price_output_per_1m_usd, enabled, context_window,
                max_output_tokens)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (name) DO NOTHING""",
            (
                rec.name,
                rec.type,
                rec.base_url,
                rec.api_key,
                rec.api_key_env,
                rec.priority,
                rec.weight,
                rec.timeout_s,
                rec.price_input_per_1m_usd,
                rec.price_output_per_1m_usd,
                rec.enabled,
                rec.context_window,
                rec.max_output_tokens,
            ),
        )
        return cur.rowcount

    def seed_backends(self, backends: list[BackendConfig]) -> int:
        """把 TOML 后端 seed 进 DB：仅插入 DB 中不存在的 name，返回新插入数量。"""
        inserted = 0
        with self._pool.connection() as conn:
            with conn.transaction():
                for b in backends:
                    rec = BackendRecord.from_config(b)
                    if self._insert_backend_row(conn, rec) > 0:
                        self._write_backend_children(conn, rec)
                        inserted += 1
        return inserted

    def replace_backends(self, backends: list[BackendRecord]) -> None:
        """原子替换全部后端（PUT /admin/backends 语义）。"""
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute("DELETE FROM backends")
                for rec in backends:
                    self._insert_backend(conn, rec)

    def list_backends(self) -> list[BackendRecord]:
        """返回全部后端，按 (priority, name) 排序。"""
        with self._pool.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM backends ORDER BY priority, name"
            ).fetchall()
            return [self._assemble_backend(conn, r) for r in rows]

    def get_backend(self, name: str) -> BackendRecord | None:
        """按 name 查后端。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM backends WHERE name = %s", (name,)
            ).fetchone()
            return self._assemble_backend(conn, row) if row else None

    def _insert_backend(self, conn: Any, rec: BackendRecord) -> None:
        """事务内插入后端主表 + 子表（不做 ON CONFLICT，调用方保证不存在）。"""
        conn.execute(
            """INSERT INTO backends
               (name, type, base_url, api_key, api_key_env,
                priority, weight, timeout_s, price_input_per_1m_usd,
                price_output_per_1m_usd, enabled, context_window,
                max_output_tokens)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                rec.name,
                rec.type,
                rec.base_url,
                rec.api_key,
                rec.api_key_env,
                rec.priority,
                rec.weight,
                rec.timeout_s,
                rec.price_input_per_1m_usd,
                rec.price_output_per_1m_usd,
                rec.enabled,
                rec.context_window,
                rec.max_output_tokens,
            ),
        )
        self._write_backend_children(conn, rec)

    def create_backend(self, rec: BackendRecord) -> bool:
        """新增单个后端；同名已存在返回 False。"""
        with self._pool.connection() as conn:
            with conn.transaction():
                if self._insert_backend_row(conn, rec) == 0:
                    return False
                self._write_backend_children(conn, rec)
            return True

    def update_backend(self, rec: BackendRecord) -> bool:
        """按 name 全量更新后端（保留原 api_key 由调用方合并）；不存在返回 False。"""
        with self._pool.connection() as conn:
            with conn.transaction():
                cur = conn.execute(
                    """UPDATE backends SET type = %s, base_url = %s, api_key = %s,
                           api_key_env = %s, priority = %s,
                           weight = %s, timeout_s = %s, price_input_per_1m_usd = %s,
                           price_output_per_1m_usd = %s, enabled = %s, context_window = %s,
                           max_output_tokens = %s
                       WHERE name = %s""",
                    (
                        rec.type,
                        rec.base_url,
                        rec.api_key,
                        rec.api_key_env,
                        rec.priority,
                        rec.weight,
                        rec.timeout_s,
                        rec.price_input_per_1m_usd,
                        rec.price_output_per_1m_usd,
                        rec.enabled,
                        rec.context_window,
                        rec.max_output_tokens,
                        rec.name,
                    ),
                )
                if cur.rowcount == 0:
                    return False
                self._write_backend_children(conn, rec)
                return True

    def delete_backend(self, name: str) -> bool:
        """删除后端（子表由外键级联删除）；不存在返回 False。"""
        with self._pool.connection() as conn:
            cur = conn.execute("DELETE FROM backends WHERE name = %s", (name,))
            return cur.rowcount > 0

    # ------------------------------------------------------------------ api keys
    def count_keys(self) -> int:
        """返回 api_keys 表全部记录数（用于首次运行初始化判断）。"""
        with self._pool.connection() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM api_keys").fetchone()
        return int(row["cnt"] if row is not None else 0)

    def create_key(self, record: ApiKeyRecord) -> None:
        """插入一条 Key 记录。"""
        if not record.created_at:
            record.created_at = utc_now_iso()
        with self._pool.connection() as conn:
            conn.execute(
                """INSERT INTO api_keys
                   (id, key_hash, prefix, tenant, name, rpm_limit, tpm_limit,
                    daily_token_quota, daily_cost_budget_usd, status, created_at, revoked_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    record.id,
                    record.key_hash,
                    record.prefix,
                    record.tenant,
                    record.name,
                    record.rpm_limit,
                    record.tpm_limit,
                    record.daily_token_quota,
                    record.daily_cost_budget_usd,
                    record.status,
                    record.created_at,
                    record.revoked_at,
                ),
            )

    def _row_to_key(self, row: dict[str, Any]) -> ApiKeyRecord:
        return ApiKeyRecord(
            id=row["id"],
            key_hash=row["key_hash"],
            prefix=row["prefix"],
            tenant=row["tenant"],
            name=row["name"],
            rpm_limit=row["rpm_limit"],
            tpm_limit=row.get("tpm_limit", 0),
            daily_token_quota=row["daily_token_quota"],
            daily_cost_budget_usd=float(row.get("daily_cost_budget_usd", 0.0) or 0.0),
            status=row["status"],
            created_at=row["created_at"],
            revoked_at=row["revoked_at"],
        )

    def get_key_by_hash(self, key_hash: str) -> ApiKeyRecord | None:
        """按哈希查询 Key。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                "SELECT * FROM api_keys WHERE key_hash = %s", (key_hash,)
            ).fetchone()
        return self._row_to_key(row) if row else None

    def get_key_by_id(self, key_id: str) -> ApiKeyRecord | None:
        """按 id 查询 Key。"""
        with self._pool.connection() as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE id = %s", (key_id,)).fetchone()
        return self._row_to_key(row) if row else None

    def list_keys(self, tenant: str | None = None) -> list[ApiKeyRecord]:
        """列出 Key（可按 tenant 过滤），按创建时间倒序。"""
        with self._pool.connection() as conn:
            if tenant:
                rows = conn.execute(
                    "SELECT * FROM api_keys WHERE tenant = %s ORDER BY created_at DESC, id DESC",
                    (tenant,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM api_keys ORDER BY created_at DESC, id DESC"
                ).fetchall()
        return [self._row_to_key(r) for r in rows]

    def revoke_key(self, key_id: str) -> bool:
        """吊销 Key（幂等：已吊销返回 True）；不存在返回 False。"""
        now = utc_now_iso()
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT status FROM api_keys WHERE id = %s FOR UPDATE", (key_id,)
                ).fetchone()
                if row is None:
                    return False
                if row["status"] != "revoked":
                    conn.execute(
                        "UPDATE api_keys SET status = 'revoked', revoked_at = %s WHERE id = %s",
                        (now, key_id),
                    )
        return True

    def update_key_status(self, key_id: str, status: str) -> bool:
        """更新 Key 状态（active / disabled）；不存在返回 False。"""
        with self._pool.connection() as conn:
            cur = conn.execute(
                "UPDATE api_keys SET status = %s WHERE id = %s", (status, key_id)
            )
            return cur.rowcount > 0

    def update_key_limits(
        self,
        key_id: str,
        *,
        rpm_limit: int | None = None,
        tpm_limit: int | None = None,
        daily_token_quota: int | None = None,
        daily_cost_budget_usd: float | None = None,
    ) -> bool:
        """更新 Key 的限流/配额参数（None 表示不变）；不存在返回 False。"""
        sets: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("rpm_limit", rpm_limit),
            ("tpm_limit", tpm_limit),
            ("daily_token_quota", daily_token_quota),
            ("daily_cost_budget_usd", daily_cost_budget_usd),
        ):
            if value is not None:
                sets.append(f"{column} = %s")
                params.append(value)
        if not sets:
            return self.get_key_by_id(key_id) is not None
        params.append(key_id)
        with self._pool.connection() as conn:
            cur = conn.execute(
                f"UPDATE api_keys SET {', '.join(sets)} WHERE id = %s", params
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------ usage
    def insert_usage(self, record: UsageRecord) -> int:
        """追加一条 usage 记录，返回自增 id。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                """INSERT INTO usage
                   (ts, trace_id, key_id, tenant, requested_model, upstream_model, backend,
                    prompt_tokens, completion_tokens, latency_ms, ttft_ms, status, error,
                    cost_usd, attempts, stream, endpoint)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   RETURNING id""",
                (
                    record.ts,
                    record.trace_id,
                    record.key_id,
                    record.tenant,
                    record.requested_model,
                    record.upstream_model,
                    record.backend,
                    record.prompt_tokens,
                    record.completion_tokens,
                    record.latency_ms,
                    record.ttft_ms,
                    record.status,
                    record.error,
                    record.cost_usd,
                    record.attempts,
                    record.stream,
                    record.endpoint,
                ),
            ).fetchone()
            record.id = int(row["id"])
        return record.id

    def sum_tokens_since(self, key_id: str, since_iso: str) -> int:
        """某 Key 自 since_iso 起的 prompt+completion token 总量（日配额/TPM 用）。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                """SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total
                   FROM usage WHERE key_id = %s AND ts >= %s""",
                (key_id, since_iso),
            ).fetchone()
        return int(row["total"])

    def sum_cost_since(self, key_id: str, since_iso: str) -> float:
        """某 Key 自 since_iso 起的累计成本（USD，日预算用）。"""
        with self._pool.connection() as conn:
            row = conn.execute(
                """SELECT COALESCE(SUM(cost_usd), 0.0) AS total
                   FROM usage WHERE key_id = %s AND ts >= %s""",
                (key_id, since_iso),
            ).fetchone()
        return float(row["total"])

    def _usage_where(
        self,
        *,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        endpoint: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for name, value in (
            ("key_id", key_id),
            ("tenant", tenant),
            ("model", model),
            ("backend", backend),
            ("endpoint", endpoint),
        ):
            if value:
                clauses.append(f"{_USAGE_FILTER_COLUMNS[name]} = %s")
                params.append(value)
        if since:
            clauses.append("ts >= %s")
            params.append(since)
        if until:
            clauses.append("ts <= %s")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def _row_to_usage(self, row: dict[str, Any]) -> UsageRecord:
        return UsageRecord(
            id=row["id"],
            ts=row["ts"],
            trace_id=row["trace_id"],
            key_id=row["key_id"],
            tenant=row["tenant"],
            requested_model=row["requested_model"],
            upstream_model=row["upstream_model"],
            backend=row["backend"],
            prompt_tokens=row["prompt_tokens"],
            completion_tokens=row["completion_tokens"],
            latency_ms=row["latency_ms"],
            ttft_ms=row["ttft_ms"],
            status=row["status"],
            error=row["error"],
            cost_usd=row["cost_usd"],
            attempts=row["attempts"],
            stream=bool(row["stream"]),
            endpoint=row.get("endpoint") or "chat",
        )

    def query_usage(
        self,
        *,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        endpoint: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[UsageRecord]:
        """按过滤条件查询 usage 明细，按时间倒序。"""
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend,
            endpoint=endpoint, since=since, until=until
        )
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM usage {where} ORDER BY id DESC LIMIT %s OFFSET %s",
                (*params, limit, offset),
            ).fetchall()
        return [self._row_to_usage(r) for r in rows]

    def usage_summary(
        self,
        *,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        endpoint: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> dict[str, Any]:
        """汇总请求数、token 与成本。"""
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend,
            endpoint=endpoint, since=since, until=until
        )
        with self._pool.connection() as conn:
            row = conn.execute(
                f"""SELECT COUNT(*) AS requests,
                           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                           COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                           COALESCE(SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), 0) AS errors
                    FROM usage {where}""",
                params,
            ).fetchone()
        prompt = int(row["prompt_tokens"])
        completion = int(row["completion_tokens"])
        return {
            "requests": int(row["requests"]),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": prompt + completion,
            "cost_usd": round(float(row["cost_usd"]), 8),
            "errors": int(row["errors"]),
        }

    def aggregate_usage(
        self,
        *,
        group_by: str,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        endpoint: str | None = None,
        since: str | None = None,
        until: str | None = None,
    ) -> list[dict[str, Any]]:
        """按 key/tenant/model/backend/day 聚合请求数、token 与成本。"""
        if group_by not in _GROUP_COLUMNS:
            raise ValueError(f"不支持的 group_by: {group_by}")
        expr = _GROUP_COLUMNS[group_by]
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend,
            endpoint=endpoint, since=since, until=until
        )
        with self._pool.connection() as conn:
            rows = conn.execute(
                f"""SELECT {expr} AS grp,
                           COUNT(*) AS requests,
                           COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                           COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                           COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                           COALESCE(SUM(CASE WHEN status != 'ok' THEN 1 ELSE 0 END), 0) AS errors
                    FROM usage {where}
                    GROUP BY grp
                    ORDER BY grp""",
                params,
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            prompt = int(r["prompt_tokens"])
            completion = int(r["completion_tokens"])
            out.append(
                {
                    "group": r["grp"],
                    "requests": int(r["requests"]),
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "total_tokens": prompt + completion,
                    "cost_usd": round(float(r["cost_usd"]), 8),
                    "errors": int(r["errors"]),
                }
            )
        return out
