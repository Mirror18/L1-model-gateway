"""用量记账：计算成本、写入 usage 表并返回记录。"""
from __future__ import annotations

from gateway.core.cost import compute_cost
from gateway.store.postgres import BackendRecord, Store, UsageRecord, utc_now_iso


def record_usage(
    store: Store,
    *,
    trace_id: str,
    key_id: str,
    tenant: str,
    requested_model: str,
    upstream_model: str = "",
    backend: BackendRecord | None = None,
    backend_name: str | None = None,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    latency_ms: float = 0.0,
    ttft_ms: float | None = None,
    status: str = "ok",
    error: str | None = None,
    attempts: int = 1,
    stream: bool = False,
    endpoint: str = "chat",
) -> UsageRecord:
    """按后端单价快照计算成本并追加一条 usage 记录。

    backend 提供时取其 name 与单价；错误路径可只给 backend_name（成本为 0）。
    """
    if backend is not None:
        cost = compute_cost(
            prompt_tokens,
            completion_tokens,
            price_input_per_1m_usd=backend.price_input_per_1m_usd,
            price_output_per_1m_usd=backend.price_output_per_1m_usd,
        )
        name = backend.name
    else:
        cost = 0.0
        name = backend_name or ""
    rec = UsageRecord(
        ts=utc_now_iso(),
        trace_id=trace_id,
        key_id=key_id,
        tenant=tenant,
        requested_model=requested_model,
        upstream_model=upstream_model,
        backend=name,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        latency_ms=round(latency_ms, 2),
        ttft_ms=None if ttft_ms is None else round(ttft_ms, 2),
        status=status,
        error=error,
        cost_usd=cost,
        attempts=attempts,
        stream=stream,
        endpoint=endpoint,
    )
    store.insert_usage(rec)
    return rec
