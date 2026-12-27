"""全链路 Trace 查询与 Span Tree 重组测试。"""
from __future__ import annotations

import json
from pathlib import Path

from gateway.api.app import create_app
from gateway.config import GatewayConfig
from tests.conftest import TEST_DB_URL, TEST_REDIS_URL, TEST_SCHEMA
from tests.stubs import backend

ADMIN = {"Authorization": "Bearer admin-secret"}


def _write_jsonl(path: Path, events: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8"
    )


def _event(**kw):
    base = {
        "ts": "2026-12-27T10:00:00Z",
        "trace_id": "tr_a",
        "span_id": "sp_root",
        "parent_id": None,
        "layer": "L1",
        "kind": "llm",
        "name": "chat_completion",
        "model": "qwen3-0.6b",
        "input_tokens": 10,
        "output_tokens": 5,
        "cost_usd": 0.0,
        "latency_ms": 100.0,
        "status": "ok",
        "error": None,
        "attrs": {},
    }
    base.update(kw)
    return base


def _client(tmp_path: Path):
    trace_dir = tmp_path / "traces"
    cfg = GatewayConfig.from_dict(
        {
            "server": {
                "database_url": TEST_DB_URL,
                "db_schema": TEST_SCHEMA,
                "redis_url": TEST_REDIS_URL,
                "trace_dir": str(trace_dir),
                "admin_token": "admin-secret",
            },
            "backends": [{"name": "l0", "base_url": "http://127.0.0.1:9/v1", "models": ["m"]}],
        }
    )
    from fastapi.testclient import TestClient
    from tests.stubs import FakeClient

    app = create_app(cfg, client_factory=lambda rec: FakeClient(rec.name, models=rec.models))
    return TestClient(app), trace_dir


def test_list_traces_reverse_order_filters_and_pagination(tmp_path):
    client, trace_dir = _client(tmp_path)
    events = [
        _event(span_id="sp_1", trace_id="tr_a", ts="2026-12-27T10:00:01Z"),
        _event(span_id="sp_2", trace_id="tr_a", ts="2026-12-27T10:00:02Z", layer="L0"),
        _event(span_id="sp_3", trace_id="tr_b", ts="2026-12-27T10:00:03Z", status="error", error="boom"),
        _event(span_id="sp_4", trace_id="tr_b", ts="2026-12-27T10:00:04Z", kind="tool", layer="L2"),
    ]
    _write_jsonl(trace_dir / "trace.jsonl", events)
    _write_jsonl(trace_dir / "trace_old.jsonl", [_event(span_id="sp_0", trace_id="tr_old", ts="2026-12-27T09:00:00Z")])
    import os

    os.utime(trace_dir / "trace.jsonl", (2000000000, 2000000000))
    os.utime(trace_dir / "trace_old.jsonl", (1900000000, 1900000000))

    assert client.get("/admin/traces").status_code == 401
    all_resp = client.get("/admin/traces", headers=ADMIN).json()
    assert all_resp["returned"] == 5 and all_resp["has_more"] is False
    # trace.jsonl 较新，倒序在前
    assert [e["span_id"] for e in all_resp["items"]] == ["sp_4", "sp_3", "sp_2", "sp_1", "sp_0"]

    filtered = client.get("/admin/traces?trace_id=tr_a&layer=L0", headers=ADMIN).json()
    assert [e["span_id"] for e in filtered["items"]] == ["sp_2"]

    errors = client.get("/admin/traces?status=error", headers=ADMIN).json()
    assert [e["span_id"] for e in errors["items"]] == ["sp_3"]

    tools = client.get("/admin/traces?kind=tool", headers=ADMIN).json()
    assert [e["span_id"] for e in tools["items"]] == ["sp_4"]

    page = client.get("/admin/traces?limit=2&offset=1", headers=ADMIN).json()
    assert [e["span_id"] for e in page["items"]] == ["sp_3", "sp_2"]
    assert page["has_more"] is True and page["limit"] == 2 and page["offset"] == 1


def test_trace_tree_rebuilds_parent_child_and_summary(tmp_path):
    client, trace_dir = _client(tmp_path)
    events = [
        _event(span_id="sp_root", trace_id="tr_tree", layer="L1", latency_ms=300.0, ts="2026-12-27T10:00:00Z"),
        _event(
            span_id="sp_l0", parent_id="sp_root", trace_id="tr_tree", layer="L0",
            latency_ms=200.0, ts="2026-12-27T10:00:00Z", input_tokens=20, output_tokens=8,
            attrs={"ttft_ms": 50.0},
        ),
        _event(
            span_id="sp_tool", parent_id="sp_l0", trace_id="tr_tree", layer="L2", kind="tool",
            name="calc.add", status="error", error="tool failed", latency_ms=50.0,
            ts="2026-12-27T10:00:00Z",
        ),
        _event(span_id="sp_orphan", parent_id="sp_missing", trace_id="tr_tree", layer="L3", ts="2026-12-27T10:00:01Z"),
    ]
    _write_jsonl(trace_dir / "trace.jsonl", events)

    resp = client.get("/admin/traces/tr_tree/tree", headers=ADMIN)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    summary = data["summary"]
    assert summary["trace_id"] == "tr_tree"
    assert summary["span_count"] == 4
    assert summary["root_count"] == 2  # sp_root + 孤儿 sp_orphan
    assert set(summary["layers"]) == {"L0", "L1", "L2", "L3"}
    assert summary["status"] == "error" and summary["error_count"] == 1
    assert summary["errors"][0]["name"] == "calc.add"
    assert summary["total_input_tokens"] == 50

    root = next(n for n in data["tree"] if n["span_id"] == "sp_root")
    assert root["depth"] == 0
    child = root["children"][0]
    assert child["span_id"] == "sp_l0" and child["depth"] == 1
    grandchild = child["children"][0]
    assert grandchild["span_id"] == "sp_tool" and grandchild["depth"] == 2
    assert grandchild["end_offset_ms"] >= grandchild["start_offset_ms"] >= 0
    assert client.get("/admin/traces/tr_missing/tree", headers=ADMIN).status_code == 404
    assert client.get("/admin/traces/tr_missing/tree", headers=ADMIN).json()["error"]["code"] == "trace_not_found"


def test_trace_tree_handles_cycles_without_hanging(tmp_path):
    client, trace_dir = _client(tmp_path)
    events = [
        _event(span_id="sp_a", parent_id="sp_b", trace_id="tr_cycle"),
        _event(span_id="sp_b", parent_id="sp_a", trace_id="tr_cycle"),
    ]
    _write_jsonl(trace_dir / "trace.jsonl", events)
    resp = client.get("/admin/traces/tr_cycle/tree", headers=ADMIN)
    assert resp.status_code == 200
    data = resp.json()
    assert data["summary"]["span_count"] == 2
    # 环被断开放到一个提升的根下，避免无限递归与节点丢失
    assert len(data["tree"]) == 1
    assert data["tree"][0]["children"][0]["span_id"] in {"sp_a", "sp_b"}
