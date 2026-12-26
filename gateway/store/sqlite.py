"""SQLite 持久化：api_keys / backends / usage 三张表的初始化与 CRUD/聚合。"""
from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator

from gateway.config import BackendConfig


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
    daily_token_quota: int = 1_000_000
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
            "daily_token_quota": self.daily_token_quota,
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
    timeout_s: float = 60.0
    price_input_per_1m_usd: float = 0.0
    price_output_per_1m_usd: float = 0.0
    enabled: bool = True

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
            timeout_s=b.timeout_s,
            price_input_per_1m_usd=b.price_input_per_1m_usd,
            price_output_per_1m_usd=b.price_output_per_1m_usd,
            enabled=b.enabled,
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
            timeout_s=self.timeout_s,
            price_input_per_1m_usd=self.price_input_per_1m_usd,
            price_output_per_1m_usd=self.price_output_per_1m_usd,
            enabled=self.enabled,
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
            "timeout_s": self.timeout_s,
            "price_input_per_1m_usd": self.price_input_per_1m_usd,
            "price_output_per_1m_usd": self.price_output_per_1m_usd,
            "enabled": self.enabled,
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
}

_GROUP_COLUMNS = {
    "key": "key_id",
    "tenant": "tenant",
    "model": "requested_model",
    "backend": "backend",
    "day": "substr(ts, 1, 10)",
}


class Store:
    """SQLite 存储门面：每次操作独立连接，WAL 模式，线程安全（单进程 MVP 足够）。"""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        if self.db_path != ":memory:":
            parent = os.path.dirname(os.path.abspath(self.db_path))
            os.makedirs(parent, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        """建立三张表与索引；可重复调用。"""
        with self._conn() as conn:
            if self.db_path != ":memory:":
                conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    id TEXT PRIMARY KEY,
                    key_hash TEXT NOT NULL UNIQUE,
                    prefix TEXT NOT NULL,
                    tenant TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    rpm_limit INTEGER NOT NULL DEFAULT 60,
                    daily_token_quota INTEGER NOT NULL DEFAULT 1000000,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    revoked_at TEXT
                );
                CREATE TABLE IF NOT EXISTS backends (
                    name TEXT PRIMARY KEY,
                    type TEXT NOT NULL DEFAULT 'openai',
                    base_url TEXT NOT NULL,
                    api_key TEXT NOT NULL DEFAULT '',
                    api_key_env TEXT NOT NULL DEFAULT '',
                    models TEXT NOT NULL DEFAULT '[]',
                    model_map TEXT NOT NULL DEFAULT '{}',
                    priority INTEGER NOT NULL DEFAULT 100,
                    timeout_s REAL NOT NULL DEFAULT 60.0,
                    price_input_per_1m_usd REAL NOT NULL DEFAULT 0.0,
                    price_output_per_1m_usd REAL NOT NULL DEFAULT 0.0,
                    enabled INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    tenant TEXT NOT NULL,
                    requested_model TEXT NOT NULL,
                    upstream_model TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    latency_ms REAL NOT NULL DEFAULT 0.0,
                    ttft_ms REAL,
                    status TEXT NOT NULL DEFAULT 'ok',
                    error TEXT,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    attempts INTEGER NOT NULL DEFAULT 1,
                    stream INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
                CREATE INDEX IF NOT EXISTS idx_usage_key_ts ON usage(key_id, ts);
                CREATE INDEX IF NOT EXISTS idx_usage_tenant_ts ON usage(tenant, ts);
                """
            )

    # ------------------------------------------------------------------ backends
    def seed_backends(self, backends: list[BackendConfig]) -> int:
        """把 TOML 后端 seed 进 DB：仅插入 DB 中不存在的 name，返回新插入数量。"""
        inserted = 0
        with self._conn() as conn:
            for b in backends:
                rec = BackendRecord.from_config(b)
                cur = conn.execute(
                    """INSERT OR IGNORE INTO backends
                       (name, type, base_url, api_key, api_key_env, models, model_map,
                        priority, timeout_s, price_input_per_1m_usd, price_output_per_1m_usd, enabled)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rec.name,
                        rec.type,
                        rec.base_url,
                        rec.api_key,
                        rec.api_key_env,
                        json.dumps(rec.models, ensure_ascii=False),
                        json.dumps(rec.model_map, ensure_ascii=False),
                        rec.priority,
                        rec.timeout_s,
                        rec.price_input_per_1m_usd,
                        rec.price_output_per_1m_usd,
                        int(rec.enabled),
                    ),
                )
                inserted += cur.rowcount
        return inserted

    def replace_backends(self, backends: list[BackendRecord]) -> None:
        """原子替换全部后端（PUT /admin/backends 语义）。"""
        with self._conn() as conn:
            conn.execute("DELETE FROM backends")
            for rec in backends:
                conn.execute(
                    """INSERT INTO backends
                       (name, type, base_url, api_key, api_key_env, models, model_map,
                        priority, timeout_s, price_input_per_1m_usd, price_output_per_1m_usd, enabled)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        rec.name,
                        rec.type,
                        rec.base_url,
                        rec.api_key,
                        rec.api_key_env,
                        json.dumps(rec.models, ensure_ascii=False),
                        json.dumps(rec.model_map, ensure_ascii=False),
                        rec.priority,
                        rec.timeout_s,
                        rec.price_input_per_1m_usd,
                        rec.price_output_per_1m_usd,
                        int(rec.enabled),
                    ),
                )

    def _row_to_backend(self, row: sqlite3.Row) -> BackendRecord:
        return BackendRecord(
            name=row["name"],
            type=row["type"],
            base_url=row["base_url"],
            api_key=row["api_key"],
            api_key_env=row["api_key_env"],
            models=json.loads(row["models"]),
            model_map=json.loads(row["model_map"]),
            priority=row["priority"],
            timeout_s=row["timeout_s"],
            price_input_per_1m_usd=row["price_input_per_1m_usd"],
            price_output_per_1m_usd=row["price_output_per_1m_usd"],
            enabled=bool(row["enabled"]),
        )

    def list_backends(self) -> list[BackendRecord]:
        """返回全部后端，按 (priority, name) 排序。"""
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM backends ORDER BY priority, name").fetchall()
        return [self._row_to_backend(r) for r in rows]

    def get_backend(self, name: str) -> BackendRecord | None:
        """按 name 查后端。"""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM backends WHERE name = ?", (name,)).fetchone()
        return self._row_to_backend(row) if row else None

    # ------------------------------------------------------------------ api keys
    def create_key(self, record: ApiKeyRecord) -> None:
        """插入一条 Key 记录。"""
        if not record.created_at:
            record.created_at = utc_now_iso()
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO api_keys
                   (id, key_hash, prefix, tenant, name, rpm_limit, daily_token_quota,
                    status, created_at, revoked_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.key_hash,
                    record.prefix,
                    record.tenant,
                    record.name,
                    record.rpm_limit,
                    record.daily_token_quota,
                    record.status,
                    record.created_at,
                    record.revoked_at,
                ),
            )

    def _row_to_key(self, row: sqlite3.Row) -> ApiKeyRecord:
        return ApiKeyRecord(
            id=row["id"],
            key_hash=row["key_hash"],
            prefix=row["prefix"],
            tenant=row["tenant"],
            name=row["name"],
            rpm_limit=row["rpm_limit"],
            daily_token_quota=row["daily_token_quota"],
            status=row["status"],
            created_at=row["created_at"],
            revoked_at=row["revoked_at"],
        )

    def get_key_by_hash(self, key_hash: str) -> ApiKeyRecord | None:
        """按哈希查询 Key。"""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE key_hash = ?", (key_hash,)).fetchone()
        return self._row_to_key(row) if row else None

    def get_key_by_id(self, key_id: str) -> ApiKeyRecord | None:
        """按 id 查询 Key。"""
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE id = ?", (key_id,)).fetchone()
        return self._row_to_key(row) if row else None

    def list_keys(self, tenant: str | None = None) -> list[ApiKeyRecord]:
        """列出 Key（可按 tenant 过滤），按创建时间倒序。"""
        with self._conn() as conn:
            if tenant:
                rows = conn.execute(
                    "SELECT * FROM api_keys WHERE tenant = ? ORDER BY created_at DESC, id DESC",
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
        with self._conn() as conn:
            row = conn.execute("SELECT status FROM api_keys WHERE id = ?", (key_id,)).fetchone()
            if row is None:
                return False
            if row["status"] != "revoked":
                conn.execute(
                    "UPDATE api_keys SET status = 'revoked', revoked_at = ? WHERE id = ?",
                    (now, key_id),
                )
            return True

    # ------------------------------------------------------------------ usage
    def insert_usage(self, record: UsageRecord) -> int:
        """追加一条 usage 记录，返回自增 id。"""
        with self._conn() as conn:
            cur = conn.execute(
                """INSERT INTO usage
                   (ts, trace_id, key_id, tenant, requested_model, upstream_model, backend,
                    prompt_tokens, completion_tokens, latency_ms, ttft_ms, status, error,
                    cost_usd, attempts, stream)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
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
                    int(record.stream),
                ),
            )
            record.id = int(cur.lastrowid)
        return record.id

    def sum_tokens_since(self, key_id: str, since_iso: str) -> int:
        """某 Key 自 since_iso 起的 prompt+completion token 总量（日配额用）。"""
        with self._conn() as conn:
            row = conn.execute(
                """SELECT COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS total
                   FROM usage WHERE key_id = ? AND ts >= ?""",
                (key_id, since_iso),
            ).fetchone()
        return int(row["total"])

    def _usage_where(
        self,
        *,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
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
        ):
            if value:
                clauses.append(f"{_USAGE_FILTER_COLUMNS[name]} = ?")
                params.append(value)
        if since:
            clauses.append("ts >= ?")
            params.append(since)
        if until:
            clauses.append("ts <= ?")
            params.append(until)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def _row_to_usage(self, row: sqlite3.Row) -> UsageRecord:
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
        )

    def query_usage(
        self,
        *,
        key_id: str | None = None,
        tenant: str | None = None,
        model: str | None = None,
        backend: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[UsageRecord]:
        """按过滤条件查询 usage 明细，按时间倒序。"""
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend, since=since, until=until
        )
        with self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM usage {where} ORDER BY id DESC LIMIT ? OFFSET ?",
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
        since: str | None = None,
        until: str | None = None,
    ) -> dict[str, Any]:
        """汇总请求数、token 与成本。"""
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend, since=since, until=until
        )
        with self._conn() as conn:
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
        since: str | None = None,
        until: str | None = None,
    ) -> list[dict[str, Any]]:
        """按 key/tenant/model/backend/day 聚合请求数、token 与成本。"""
        if group_by not in _GROUP_COLUMNS:
            raise ValueError(f"不支持的 group_by: {group_by}")
        expr = _GROUP_COLUMNS[group_by]
        where, params = self._usage_where(
            key_id=key_id, tenant=tenant, model=model, backend=backend, since=since, until=until
        )
        with self._conn() as conn:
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
