"""L1 渠道（backends）存储：主表 + backend_models / backend_headers 子表读写。"""

from __future__ import annotations

from typing import Any

from gateway.config import BackendConfig
from gateway.store.records import BackendRecord


class BackendStoreMixin:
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

