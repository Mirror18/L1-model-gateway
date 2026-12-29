"""L1 API Key 存储：签发记录、哈希查询、状态与限额更新。"""

from __future__ import annotations

from typing import Any

from gateway.store.records import ApiKeyRecord, utc_now_iso


class ApiKeyStoreMixin:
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

