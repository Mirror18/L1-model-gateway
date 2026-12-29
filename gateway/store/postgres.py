"""PostgreSQL 存储门面：连接池生命周期与 schema 校验；按域拆分的 mixin 提供各表方法。"""

from __future__ import annotations

import os
import weakref
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from gateway.store.backends import BackendStoreMixin
from gateway.store.keys import ApiKeyStoreMixin
from gateway.store.records import (
    DEFAULT_DATABASE_URL,
    DEFAULT_DB_SCHEMA,
    ApiKeyRecord,
    BackendRecord,
    UsageRecord,
    utc_day_start_iso,
    utc_now_iso,
)
from gateway.store.usage import UsageStoreMixin


class Store(BackendStoreMixin, ApiKeyStoreMixin, UsageStoreMixin):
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



__all__ = [
    "Store",
    "ApiKeyRecord",
    "BackendRecord",
    "UsageRecord",
    "DEFAULT_DATABASE_URL",
    "DEFAULT_DB_SCHEMA",
    "utc_now_iso",
    "utc_day_start_iso",
]
