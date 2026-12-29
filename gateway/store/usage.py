"""L1 用量账本存储：追加记录、过滤查询与聚合报表。"""

from __future__ import annotations

from typing import Any

from gateway.store.records import _GROUP_COLUMNS, _USAGE_FILTER_COLUMNS, UsageRecord


class UsageStoreMixin:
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
