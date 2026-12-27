"""与真实 L0 引擎串联的集成测试（L0 不在 127.0.0.1:8000 运行时自动跳过）。"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.api.app import create_app
from gateway.config import GatewayConfig
from tests.conftest import TEST_DB_URL, TEST_REDIS_URL, TEST_SCHEMA

L0_HEALTH_URL = "http://127.0.0.1:8000/healthz"
ADMIN = {"Authorization": "Bearer admin-secret"}


def _l0_available() -> bool:
    try:
        return httpx.get(L0_HEALTH_URL, timeout=1.5).status_code == 200
    except Exception:  # noqa: BLE001
        return False


pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(not _l0_available(), reason="L0 引擎未在 127.0.0.1:8000 运行"),
]


def _make_client(tmp_path: Path) -> tuple[TestClient, GatewayConfig, dict[str, str]]:
    cfg = GatewayConfig.from_dict(
        {
            "server": {
                "database_url": TEST_DB_URL,
                "db_schema": TEST_SCHEMA,
                "redis_url": TEST_REDIS_URL,
                "trace_dir": str(tmp_path / "traces"),
                "admin_token": "admin-secret",
            },
            "backends": [
                {
                    "name": "l0-local",
                    "type": "openai",
                    "base_url": "http://127.0.0.1:8000/v1",
                    "models": ["qwen3-0.6b"],
                    "priority": 10,
                    "timeout_s": 120.0,
                }
            ],
        }
    )
    app = create_app(cfg)
    # 用 with 让 TestClient 维持单一事件循环（httpx 连接池绑定该循环）
    client = TestClient(app)
    return client, cfg, app


def test_real_l0_non_stream_and_stream(tmp_path):
    client, cfg, app = _make_client(tmp_path)
    with client:
        key = client.post("/admin/keys", json={"tenant": "itest"}, headers=ADMIN).json()["key"]
        headers = {"Authorization": f"Bearer {key}"}
        body = {
            "model": "qwen3-0.6b",
            "messages": [{"role": "user", "content": "只回答一个字：好"}],
            "max_tokens": 32,
        }
        resp = client.post("/v1/chat/completions", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["choices"] and data["usage"]["prompt_tokens"] > 0
        assert data["usage"]["completion_tokens"] > 0

        stream_resp = client.post(
            "/v1/chat/completions",
            json={**body, "stream": True},
            headers=headers,
        )
        assert stream_resp.status_code == 200
        assert "data: [DONE]" in stream_resp.text

        items = client.get("/admin/usage", headers=ADMIN).json()["items"]
        assert len(items) == 2
        for item in items:
            assert item["backend"] == "l0-local"
            assert item["requested_model"] == "qwen3-0.6b"
            assert item["prompt_tokens"] > 0 and item["completion_tokens"] > 0
            assert item["cost_usd"] == 0.0
            assert item["attempts"] == 1
        stream_item = next(i for i in items if i["stream"])
        assert stream_item["ttft_ms"] is not None

        trace_path = Path(cfg.server.trace_dir) / "trace.jsonl"
        events = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
        assert len(events) == 2
        assert all(e["layer"] == "L1" and e["attrs"]["backend"] == "l0-local" for e in events)
