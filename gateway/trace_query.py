"""全链路 Trace 查询：流式倒序读取 `*.jsonl` 并重组 Span 调用树。"""
from __future__ import annotations

import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger(__name__)


def _trace_db_enabled() -> bool:
    try:
        import sys

        root = str(Path(__file__).resolve().parents[2])
        if root not in sys.path:
            sys.path.insert(0, root)
        from platform_bridge.trace_client import backend

        return backend() == "db"
    except Exception:  # noqa: BLE001
        return os.environ.get("AICODING_TRACE_BACKEND", "file").lower() == "db"


def _trace_service_base() -> str:
    try:
        import sys

        root = str(Path(__file__).resolve().parents[2])
        if root not in sys.path:
            sys.path.insert(0, root)
        from platform_bridge import nacos_config

        value = nacos_config.get("aicoding.trace-query-url", "")
        if value:
            return value.rstrip("/")
    except Exception:  # noqa: BLE001
        pass
    return os.environ.get("AICODING_TRACE_QUERY_URL", "http://127.0.0.1:8600/api/traces").rstrip("/")


def _http_get_json(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={
        "X-User-Id": "l1-admin",
        "X-Tenant-Id": "default",
        "X-Roles": "admin",
    })
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"trace-service 响应格式异常: {str(payload)[:200]}")
    return data


def resolve_trace_files(trace_dir: str | Path) -> list[Path]:
    """解析 trace 目录/文件：返回按 mtime 倒序排列的 JSONL 文件列表。"""
    path = Path(trace_dir)
    if path.is_file():
        return [path]
    if not path.is_dir():
        return []
    files = [p for p in path.glob("*.jsonl") if p.is_file()]
    files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    return files


def _reverse_lines(path: Path, chunk_size: int = 64 * 1024) -> Iterator[str]:
    """从文件尾部按块倒序产出每一行（不整文件载入内存）。"""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        pos = fh.tell()
        remainder = b""
        while pos > 0:
            read_size = min(chunk_size, pos)
            pos -= read_size
            fh.seek(pos)
            data = fh.read(read_size) + remainder
            lines = data.split(b"\n")
            remainder = lines[0]
            for raw in reversed(lines[1:]):
                if raw.strip():
                    yield raw.decode("utf-8", "replace")
        if remainder.strip():
            yield remainder.decode("utf-8", "replace")


def _parse_event(line: str) -> dict[str, Any] | None:
    import json

    try:
        obj = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or not obj.get("trace_id"):
        return None
    return obj


def query_trace_events(
    trace_dir: str | Path,
    *,
    limit: int = 50,
    offset: int = 0,
    trace_id: str | None = None,
    layer: str | None = None,
    status: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """倒序读取 Trace，按条件过滤并分页；db 模式查询 trace-service(PG)，file 模式扫描 JSONL。"""
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    if _trace_db_enabled():
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if trace_id:
            params["trace_id"] = trace_id
        if layer:
            params["layer"] = layer
        if status:
            params["status"] = status
        if kind:
            params["kind"] = kind
        return _http_get_json(f"{_trace_service_base()}/events?{urllib.parse.urlencode(params)}")
    files = resolve_trace_files(trace_dir)
    items: list[dict[str, Any]] = []
    matched = 0
    has_more = False
    target = offset + limit
    for path in files:
        try:
            lines = _reverse_lines(path)
            for line in lines:
                event = _parse_event(line)
                if event is None:
                    continue
                if trace_id and event.get("trace_id") != trace_id:
                    continue
                if layer and str(event.get("layer") or "").upper() != layer.upper():
                    continue
                if status and str(event.get("status") or "") != status:
                    continue
                if kind and str(event.get("kind") or "") != kind:
                    continue
                matched += 1
                if matched <= offset:
                    continue
                if len(items) < limit:
                    items.append(event)
                else:
                    has_more = True
                    break
            if has_more:
                break
        except OSError:
            continue
    return {
        "items": items,
        "limit": limit,
        "offset": offset,
        "returned": len(items),
        "has_more": has_more,
        "files": [str(p) for p in files],
    }


def _ts_to_ms(ts: Any) -> float:
    if not ts:
        return 0.0
    raw = str(ts)
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp() * 1000.0


def collect_trace_events(trace_dir: str | Path, trace_id: str) -> list[dict[str, Any]]:
    """按写入顺序收集某 trace_id 的全部事件（跨文件去重保持原顺序）。"""
    import json

    files = resolve_trace_files(trace_dir)
    events: list[dict[str, Any]] = []
    for path in reversed(files):  # 最旧文件优先，保持事件写入顺序
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                if trace_id not in line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("trace_id") == trace_id:
                    events.append(obj)
        except OSError:
            continue
    return events


def _collect_db_events(trace_id: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    offset = 0
    limit = 1000
    while True:
        params = {"trace_id": trace_id, "limit": limit, "offset": offset}
        data = _http_get_json(f"{_trace_service_base()}/events?{urllib.parse.urlencode(params)}")
        items = data.get("items") or []
        events.extend(items)
        if not data.get("has_more") or not items:
            break
        offset += len(items)
    return events


def build_span_tree(trace_dir: str | Path, trace_id: str) -> dict[str, Any] | None:
    """把扁平的 Trace 事件按 span_id / parent_id 重组为树状调用拓扑。"""
    if _trace_db_enabled():
        events = _collect_db_events(trace_id)
    else:
        events = collect_trace_events(trace_dir, trace_id)
    if not events:
        return None
    return _build_span_tree_from_events(trace_id, events)


def _build_span_tree_from_events(trace_id: str, events: list[dict[str, Any]]) -> dict[str, Any]:
    base_ms = min((_ts_to_ms(ev.get("ts")) for ev in events), default=0.0)

    nodes: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for idx, ev in enumerate(events):
        span_id = str(ev.get("span_id") or f"span_missing_{idx}")
        if span_id in nodes:
            span_id = f"{span_id}#{idx}"
        start_ms = _ts_to_ms(ev.get("ts"))
        latency = float(ev.get("latency_ms") or 0.0)
        nodes[span_id] = {
            "span_id": span_id,
            "parent_id": ev.get("parent_id"),
            "layer": ev.get("layer"),
            "kind": ev.get("kind"),
            "name": ev.get("name"),
            "model": ev.get("model"),
            "status": ev.get("status"),
            "error": ev.get("error"),
            "ts": ev.get("ts"),
            "latency_ms": round(latency, 2),
            "start_offset_ms": round(max(0.0, start_ms - base_ms), 2),
            "end_offset_ms": round(max(0.0, start_ms - base_ms) + latency, 2),
            "input_tokens": ev.get("input_tokens", 0),
            "output_tokens": ev.get("output_tokens", 0),
            "cost_usd": ev.get("cost_usd", 0.0),
            "attrs": ev.get("attrs") or {},
            "children": [],
            "_order": idx,
        }
        order.append(span_id)

    roots: list[dict[str, Any]] = []
    attached: set[str] = set()
    for span_id in order:
        node = nodes[span_id]
        parent_id = node.get("parent_id")
        if parent_id and parent_id in nodes and parent_id != span_id:
            parent = nodes[parent_id]
            parent["children"].append(node)
            attached.add(span_id)
        else:
            roots.append(node)

    # 防御：若存在环（互相引用且从根不可达），断开环并把节点提升为根
    def _reachable(roots_list: list[dict[str, Any]]) -> set[str]:
        seen: set[str] = set()
        stack = list(roots_list)
        while stack:
            cur = stack.pop()
            cid = cur["span_id"]
            if cid in seen:
                continue
            seen.add(cid)
            stack.extend(cur["children"])
        return seen

    reached = _reachable(roots)
    for span_id in order:
        if span_id in reached:
            continue
        node = nodes[span_id]
        parent_id = node.get("parent_id")
        if parent_id and parent_id in nodes and parent_id != span_id:
            parent = nodes[parent_id]
            parent["children"] = [c for c in parent["children"] if c["span_id"] != span_id]
        if all(r["span_id"] != span_id for r in roots):
            roots.append(node)
        reached |= _reachable([node])

    def _sort_key(node: dict[str, Any]) -> tuple[float, int]:
        return (node["start_offset_ms"], int(node["_order"]))

    def _finalize(node: dict[str, Any], depth: int) -> None:
        node["depth"] = depth
        node.pop("_order", None)
        node["children"].sort(key=_sort_key)
        for child in node["children"]:
            _finalize(child, depth + 1)

    roots.sort(key=_sort_key)
    for root in roots:
        _finalize(root, 0)

    layers = sorted({str(n["layer"]) for n in nodes.values() if n.get("layer")})
    statuses = [str(n.get("status") or "") for n in nodes.values()]
    error_count = sum(1 for n in nodes.values() if n.get("status") not in ("ok", "success", "completed", None))
    starts = [_ts_to_ms(ev.get("ts")) for ev in events if ev.get("ts")]
    ends = [
        _ts_to_ms(ev.get("ts")) + float(ev.get("latency_ms") or 0.0) for ev in events if ev.get("ts")
    ]
    started_at = min(starts) if starts else base_ms
    finished_at = max(ends) if ends else base_ms

    def _iso(ms: float) -> str | None:
        if not ms:
            return None
        return datetime.fromtimestamp(ms / 1000.0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    summary = {
        "trace_id": trace_id,
        "span_count": len(nodes),
        "root_count": len(roots),
        "layers": layers,
        "status": "error" if error_count else "ok",
        "error_count": error_count,
        "started_at": _iso(started_at),
        "finished_at": _iso(finished_at),
        "total_latency_ms": round(max(0.0, finished_at - started_at), 2),
        "total_cost_usd": round(
            sum(float(n.get("cost_usd") or 0.0) for n in nodes.values()), 8
        ),
        "total_input_tokens": sum(int(n.get("input_tokens") or 0) for n in nodes.values()),
        "total_output_tokens": sum(int(n.get("output_tokens") or 0) for n in nodes.values()),
        "errors": [
            {
                "span_id": n["span_id"],
                "layer": n.get("layer"),
                "name": n.get("name"),
                "status": n.get("status"),
                "error": n.get("error"),
            }
            for n in nodes.values()
            if n.get("status") not in ("ok", "success", "completed", None)
        ],
    }
    return {"trace_id": trace_id, "summary": summary, "tree": roots}
