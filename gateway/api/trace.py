"""Trace 追踪：把 L1 的 llm 事件按统一格式追加到 JSONL（遵守父仓库 docs/integration.md）。"""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_WRITE_LOCK = threading.Lock()


def generate_trace_id() -> str:
    """生成 tr_<16hex> 形式的 trace_id。"""
    return f"tr_{uuid.uuid4().hex[:16]}"


def generate_span_id() -> str:
    """生成 sp_<16hex> 形式的 span_id。"""
    return f"sp_{uuid.uuid4().hex[:16]}"


def resolve_trace_path(trace_dir: str | None = None) -> Path:
    """解析 trace.jsonl 路径：参数 > AICODING_TRACE_DIR > ./traces。"""
    raw = trace_dir or os.environ.get("AICODING_TRACE_DIR", "./traces")
    path = Path(raw)
    if path.suffix == ".jsonl":
        return path
    return path / "trace.jsonl"


def _trace_db_enabled() -> bool:
    try:
        import sys as _sys
        _root = str(Path(__file__).resolve().parents[3])
        if _root not in _sys.path:
            _sys.path.insert(0, _root)
        from platform_bridge.trace_client import backend
        return backend() == "db"
    except Exception:  # noqa: BLE001
        return os.environ.get("AICODING_TRACE_BACKEND", "file").lower() == "db"


def append_trace_event(event: dict[str, Any], path: Path | None = None) -> None:
    """写一条 Trace 事件：Nacos/env 指定 db 模式时写 PG，否则追加 JSONL。"""
    if _trace_db_enabled():
        try:
            import sys as _sys
            _root = str(Path(__file__).resolve().parents[3])
            if _root not in _sys.path:
                _sys.path.insert(0, _root)
            from platform_bridge.trace_client import write_event
            write_event(event, trace_dir=resolve_trace_path().parent)
            return
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] event=degrade component=trace_db reason=insert_failed fallback=jsonl trace_id={event.get('trace_id')} error={exc}", file=sys.stderr)
            return
    target = path or resolve_trace_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(event, ensure_ascii=False) + "\n"
        with _WRITE_LOCK:
            with open(target, "a", encoding="utf-8") as f:
                f.write(line)
    except Exception as exc:  # noqa: BLE001 - Trace 失败不中断请求
        print(f"[WARN] 写入 trace 失败: {exc}", file=sys.stderr)


def emit_llm_event(
    *,
    trace_id: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: float = 0.0,
    status: str = "ok",
    error: str | None = None,
    attrs: dict[str, Any] | None = None,
    trace_dir: str | None = None,
    span_id: str | None = None,
    parent_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """构造并记录一条 L1 的 llm Trace 事件，返回事件字典。"""
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    event: dict[str, Any] = {
        "ts": ts,
        "trace_id": trace_id,
        "span_id": span_id or generate_span_id(),
        "parent_id": parent_id,
        "layer": "L1",
        "kind": "llm",
        "name": "chat_completion",
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
        "latency_ms": round(latency_ms, 2),
        "status": status,
        "error": error,
        "attrs": attrs or {},
    }
    append_trace_event(event, path=resolve_trace_path(trace_dir))
    return event
