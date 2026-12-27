"""HTTP 入口、鉴权、限流配额、流式透传、记账、回退与管理 API 的端到端测试。"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from gateway.api.app import create_app
from gateway.backends.base import BackendError
from gateway.config import GatewayConfig
from tests.stubs import FakeClient, backend, default_completion, default_stream_events, sse_event
from tests.conftest import TEST_DB_URL, TEST_REDIS_URL, TEST_SCHEMA

ADMIN = {"Authorization": "Bearer admin-secret"}
CHAT_BODY = {"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "hi"}]}


def make_env(
    tmp_path: Path,
    backends: list[Any],
    *,
    clients: dict[str, FakeClient] | None = None,
    routing: dict[str, Any] | None = None,
    limits: dict[str, Any] | None = None,
    admin_token: str = "admin-secret",
):
    raw = {
        "server": {
            "database_url": TEST_DB_URL,
            "db_schema": TEST_SCHEMA,
            "redis_url": TEST_REDIS_URL,
            "trace_dir": str(tmp_path / "traces"),
            "admin_token": admin_token,
        },
        "limits": limits or {},
        "routing": routing or {},
        "backends": [asdict(b) for b in backends],
    }
    cfg = GatewayConfig.from_dict(raw)
    if clients is None:
        clients = {b.name: FakeClient(b.name, models=b.models) for b in backends}
    app = create_app(cfg, client_factory=lambda rec: clients[rec.name])
    return cfg, app, TestClient(app), clients


def issue(client: TestClient, tenant: str = "t1", **kw: Any) -> dict[str, Any]:
    body = {"tenant": tenant, **kw}
    resp = client.post("/admin/keys", json=body, headers=ADMIN)
    assert resp.status_code == 201, resp.text
    return resp.json()


def auth_headers(key: str, trace_id: str | None = None) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {key}"}
    if trace_id:
        headers["X-Trace-Id"] = trace_id
    return headers


def trace_events(cfg: GatewayConfig) -> list[dict[str, Any]]:
    path = Path(cfg.server.trace_dir) / "trace.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


# ---------------------------------------------------------------- 基础协议 & 鉴权
def test_healthz_requires_no_auth_and_models_requires_key(tmp_path):
    b = backend("l0", ["qwen3-0.6b"])
    cfg, _, client, _ = make_env(tmp_path, [b])
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/models", headers={"Authorization": "Bearer sk-aic-bad"}).status_code == 401

    key = issue(client, tenant="acme")["key"]
    resp = client.get("/v1/models", headers=auth_headers(key))
    assert resp.status_code == 200
    ids = [m["id"] for m in resp.json()["data"]]
    assert ids == ["qwen3-0.6b"]


def test_models_aggregates_enabled_backends_and_skips_wildcard(tmp_path):
    b1 = backend("l0", ["qwen3-0.6b"], priority=10)
    b2 = backend("ollama", ["qwen2.5:7b"], priority=20)
    b3 = backend("cloud", ["gpt-4o-mini", "qwen3-0.6b"], priority=30)
    b4 = backend("wild", ["*"], priority=40)
    b5 = backend("off", ["disabled-model"], enabled=False)
    _, _, client, _ = make_env(tmp_path, [b1, b2, b3, b4, b5])
    key = issue(client)["key"]
    ids = [m["id"] for m in client.get("/v1/models", headers=auth_headers(key)).json()["data"]]
    assert ids == sorted(["qwen3-0.6b", "qwen2.5:7b", "gpt-4o-mini"])


def test_admin_key_lifecycle_and_immediate_revocation(tmp_path):
    _, _, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])])
    # 无管理令牌 / 错令牌
    assert client.post("/admin/keys", json={"tenant": "t"}).status_code == 401
    assert client.post(
        "/admin/keys", json={"tenant": "t"}, headers={"Authorization": "Bearer wrong"}
    ).json()["error"]["code"] == "admin_unauthorized"

    created = issue(client, tenant="acme", name="dev", rpm_limit=10, daily_token_quota=500)
    key = created["key"]
    assert key.startswith("sk-aic-")
    assert created["prefix"] == key[:12]
    assert "key_hash" not in created

    listed = client.get("/admin/keys", headers=ADMIN).json()["keys"]
    assert [k["id"] for k in listed] == [created["id"]]
    assert "key" not in listed[0] and "key_hash" not in listed[0]

    assert client.get("/v1/models", headers=auth_headers(key)).status_code == 200
    revoked = client.delete(f"/admin/keys/{created['id']}", headers=ADMIN)
    assert revoked.status_code == 200 and revoked.json()["status"] == "revoked"
    assert client.get("/v1/models", headers=auth_headers(key)).status_code == 401
    assert client.delete("/admin/keys/key_missing", headers=ADMIN).status_code == 404


def test_admin_without_token_only_allows_loopback(tmp_path):
    _, app, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])], admin_token="")
    # 默认 TestClient 的 client host 是 "testclient"，非 loopback → 403
    resp = client.get("/admin/keys")
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "admin_token_required"
    loop_client = TestClient(app, client=("127.0.0.1", 50000))
    assert loop_client.get("/admin/keys").status_code == 200


# ---------------------------------------------------------------- 非流式与记账
def test_non_stream_success_records_usage_cost_and_trace(tmp_path):
    b = backend("l0", ["qwen3-0.6b"], price_input=1.0, price_output=2.0)
    clients = {"l0": FakeClient("l0", chat_script=[default_completion(content="hello", prompt=1000, completion=500)])}
    cfg, _, client, clients = make_env(tmp_path, [b], clients=clients)
    key = issue(client, tenant="acme")["key"]

    resp = client.post(
        "/v1/chat/completions",
        json=CHAT_BODY,
        headers=auth_headers(key, trace_id="tr_custom_1"),
    )
    assert resp.status_code == 200
    assert resp.headers["X-Trace-Id"] == "tr_custom_1"
    assert resp.headers["X-Cost-Usd"] == "0.00200000"
    assert resp.json()["choices"][0]["message"]["content"] == "hello"
    assert clients["l0"].calls[0]["model"] == "qwen3-0.6b"
    # 层间契约：X-Trace-Id 下传后端，L2→L1→L0 共用同一 trace_id
    assert clients["l0"].trace_ids[-1] == "tr_custom_1"

    summary = client.get("/admin/usage", headers=ADMIN).json()
    assert summary["summary"] == {
        "requests": 1,
        "prompt_tokens": 1000,
        "completion_tokens": 500,
        "total_tokens": 1500,
        "cost_usd": 0.002,  # 1000*1.0/1e6 + 500*2.0/1e6
        "errors": 0,
    }
    item = summary["items"][0]
    assert item["requested_model"] == "qwen3-0.6b"
    assert item["upstream_model"] == "qwen3-0.6b"
    assert item["backend"] == "l0"
    assert item["key_id"] == client.get("/admin/keys", headers=ADMIN).json()["keys"][0]["id"]
    assert item["tenant"] == "acme"
    assert item["trace_id"] == "tr_custom_1"
    assert item["attempts"] == 1 and item["stream"] is False

    events = trace_events(cfg)
    assert len(events) == 1
    ev = events[0]
    for field in (
        "ts", "trace_id", "span_id", "parent_id", "layer", "kind", "name", "model",
        "input_tokens", "output_tokens", "cost_usd", "latency_ms", "status", "error", "attrs",
    ):
        assert field in ev
    assert ev["layer"] == "L1" and ev["kind"] == "llm" and ev["name"] == "chat_completion"
    assert ev["trace_id"] == "tr_custom_1"
    assert ev["model"] == "qwen3-0.6b"
    assert (ev["input_tokens"], ev["output_tokens"]) == (1000, 500)
    assert ev["cost_usd"] == 0.002 and ev["status"] == "ok"
    assert ev["attrs"]["backend"] == "l0"
    assert ev["attrs"]["key_id"] == item["key_id"]
    assert ev["attrs"]["tenant"] == "acme"
    assert ev["attrs"]["attempts"] == 1


def test_trace_id_generated_when_missing(tmp_path):
    cfg, _, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])])
    key = issue(client)["key"]
    resp = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(key))
    assert resp.status_code == 200
    trace_id = resp.headers["X-Trace-Id"]
    assert trace_id.startswith("tr_") and len(trace_id) == len("tr_") + 16
    assert trace_events(cfg)[0]["trace_id"] == trace_id


def test_model_map_maps_public_to_upstream_model(tmp_path):
    b = backend("l0", ["public-model"], model_map={"public-model": "qwen3-0.6b"})
    clients = {"l0": FakeClient("l0")}
    _, _, client, clients = make_env(tmp_path, [b], clients=clients)
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "public-model", "messages": []},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200
    assert clients["l0"].calls[0]["model"] == "qwen3-0.6b"
    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert item["requested_model"] == "public-model"
    assert item["upstream_model"] == "qwen3-0.6b"


def test_invalid_body_and_unknown_model(tmp_path):
    cfg, _, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])])
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions", json={"messages": []}, headers=auth_headers(key)
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_request"

    resp = client.post(
        "/v1/chat/completions",
        json={"model": "nope", "messages": []},
        headers=auth_headers(key),
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "model_not_found"

    summary = client.get("/admin/usage", headers=ADMIN).json()["summary"]
    assert summary["requests"] == 2 and summary["errors"] == 2 and summary["total_tokens"] == 0
    events = trace_events(cfg)
    assert len(events) == 2 and all(e["status"] == "error" for e in events)


# ---------------------------------------------------------------- 限流与配额
def test_rpm_limit_returns_429_with_retry_after(tmp_path):
    b = backend("l0", ["qwen3-0.6b"])
    _, _, client, _ = make_env(tmp_path, [b])
    key = issue(client, rpm_limit=1, daily_token_quota=0)["key"]
    assert client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(key)).status_code == 200
    second = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(key))
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "rate_limit_exceeded"
    assert int(second.headers["Retry-After"]) >= 1


def test_daily_token_quota_pre_reserve_and_reject(tmp_path):
    b = backend("l0", ["qwen3-0.6b"])
    clients = {"l0": FakeClient("l0", chat_script=[default_completion(prompt=200, completion=100)])}
    _, app, client, _ = make_env(
        tmp_path, [b], clients=clients, limits={"default_reserve_tokens": 512}
    )
    key = issue(client, rpm_limit=0, daily_token_quota=600)["key"]
    body = {**CHAT_BODY, "max_tokens": 512}
    first = client.post("/v1/chat/completions", json=body, headers=auth_headers(key))
    assert first.status_code == 200
    ctx = app.state.ctx
    key_id = client.get("/admin/keys", headers=ADMIN).json()["keys"][0]["id"]
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    assert ctx.limiter.in_flight(key_id, today) == 0  # 请求完成已释放预扣

    # 已用 300，再预扣 512 > 600 → 429 quota_exceeded
    second = client.post("/v1/chat/completions", json=body, headers=auth_headers(key))
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "quota_exceeded"
    summary = client.get("/admin/usage", headers=ADMIN).json()["summary"]
    assert summary["requests"] == 2
    assert summary["total_tokens"] == 300
    assert summary["errors"] == 1


# ---------------------------------------------------------------- 流式
def test_stream_passthrough_hides_usage_chunk_by_default(tmp_path):
    b = backend("l0", ["qwen3-0.6b"], price_input=1.0, price_output=2.0)
    clients = {"l0": FakeClient("l0", stream_script=[default_stream_events(text="he", prompt=3, completion=4)])}
    cfg, _, client, clients = make_env(tmp_path, [b], clients=clients)
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json={**CHAT_BODY, "stream": True},
        headers=auth_headers(key, trace_id="tr_stream_1"),
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers["X-Trace-Id"] == "tr_stream_1"
    text = resp.text
    assert "he" in text and "data: [DONE]" in text
    assert '"usage"' not in text  # 客户端没要 include_usage → 末 usage chunk 被吞
    assert clients["l0"].calls[0]["stream_options"]["include_usage"] is True
    assert clients["l0"].trace_ids[-1] == "tr_stream_1"

    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert (item["prompt_tokens"], item["completion_tokens"]) == (3, 4)
    assert item["stream"] is True and item["status"] == "ok"
    assert item["cost_usd"] == round((3 * 1.0 + 4 * 2.0) / 1e6, 8)
    assert item["ttft_ms"] is not None
    ev = trace_events(cfg)[0]
    assert ev["attrs"]["stream"] is True and ev["attrs"]["ttft_ms"] is not None
    assert ev["attrs"]["attempts"] == 1


def test_stream_forwards_usage_when_client_requests_it(tmp_path):
    b = backend("l0", ["qwen3-0.6b"])
    clients = {"l0": FakeClient("l0", stream_script=[default_stream_events(prompt=5, completion=6)])}
    _, _, client, _ = make_env(tmp_path, [b], clients=clients)
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json={**CHAT_BODY, "stream": True, "stream_options": {"include_usage": True}},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200
    assert '"usage"' in resp.text and '"total_tokens": 11' in resp.text
    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert (item["prompt_tokens"], item["completion_tokens"]) == (5, 6)


def test_stream_fallback_before_first_byte_and_4xx_no_fallback(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    clients = {
        "primary": FakeClient("primary", stream_script=[BackendError("down", status_code=503)]),
        "backup": FakeClient("backup"),
    }
    _, _, client, _ = make_env(tmp_path, [b1, b2], clients=clients)
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "m", "messages": [], "stream": True},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200
    assert "hi" in resp.text and "data: [DONE]" in resp.text
    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert item["backend"] == "backup" and item["attempts"] == 2

    # 非重试 400：透传错误体，不回退，不产生 SSE
    err_body = {"error": {"message": "bad stream param", "type": "invalid_request_error", "code": "bad"}}
    clients2 = {
        "primary": FakeClient("primary", stream_script=[BackendError("bad", status_code=400, body=err_body)]),
        "backup": FakeClient("backup"),
    }
    _, _, client2, _ = make_env(tmp_path / "case2", [b1, b2], clients=clients2)
    key2 = issue(client2)["key"]
    resp = client2.post(
        "/v1/chat/completions",
        json={"model": "m", "messages": [], "stream": True},
        headers=auth_headers(key2),
    )
    assert resp.status_code == 400
    assert resp.json() == err_body
    assert clients2["backup"].calls == []


# ---------------------------------------------------------------- 失败回退 & 管理统计
def test_non_stream_fallback_records_attempts_and_backend_cost(tmp_path):
    b1 = backend("primary", ["m"], priority=10, price_input=10.0, price_output=10.0)
    b2 = backend("backup", ["m"], priority=20, price_input=1.0, price_output=1.0)
    clients = {
        "primary": FakeClient("primary", chat_script=[BackendError("down", status_code=503)]),
        "backup": FakeClient("backup", chat_script=[default_completion(prompt=100, completion=50)]),
    }
    cfg, _, client, _ = make_env(tmp_path, [b1, b2], clients=clients)
    key = issue(client)["key"]
    resp = client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_headers(key))
    assert resp.status_code == 200
    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert item["backend"] == "backup" and item["attempts"] == 2
    # 成本按实际服务的后端单价（backup 1.0/1M）
    assert item["cost_usd"] == round((100 * 1.0 + 50 * 1.0) / 1e6, 8)
    ev = trace_events(cfg)[0]
    assert ev["status"] == "ok"
    assert ev["attrs"]["backend"] == "backup" and ev["attrs"]["attempts"] == 2
    assert ev["attrs"]["backend_errors"][0]["backend"] == "primary"


def test_all_backends_failed_and_upstream_auth_error_mapping(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    clients = {"primary": FakeClient("primary", chat_script=[BackendError("bad key", status_code=401)])}
    _, _, client, _ = make_env(tmp_path, [b1], clients=clients)
    key = issue(client)["key"]
    resp = client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_headers(key))
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "backend_auth_error"


def test_cooldown_visible_in_admin_backends(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    clients = {
        "primary": FakeClient("primary", chat_script=[
            BackendError("d1", status_code=503), BackendError("d2", status_code=503)
        ]),
        "backup": FakeClient("backup"),
    }
    _, _, client, clients = make_env(
        tmp_path, [b1, b2], clients=clients, routing={"allowed_fails": 2, "cooldown_s": 60}
    )
    key = issue(client)["key"]
    for _ in range(2):
        r = client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_headers(key))
        assert r.status_code == 200
    backends = {b["name"]: b for b in client.get("/admin/backends", headers=ADMIN).json()["backends"]}
    assert backends["primary"]["cooldown_remaining_s"] > 0
    assert backends["backup"]["cooldown_remaining_s"] == 0
    # 第 3 次请求冷却跳过 primary，直接命中 backup（attempts=1）
    r = client.post("/v1/chat/completions", json={"model": "m", "messages": []}, headers=auth_headers(key))
    assert r.status_code == 200
    item = client.get("/admin/usage", headers=ADMIN).json()["items"][0]
    assert item["backend"] == "backup" and item["attempts"] == 1
    assert len(clients["primary"].calls) == 2


def test_admin_usage_filters_aggregate_and_costs(tmp_path):
    b1 = backend("l0", ["qwen3-0.6b"], priority=10, price_input=1.0, price_output=2.0)
    b2 = backend("cloud", ["gpt-4o-mini"], priority=20, price_input=0.5, price_output=1.0)
    clients = {
        "l0": FakeClient("l0", chat_script=[default_completion(prompt=1000, completion=500)]),
        "cloud": FakeClient("cloud", chat_script=[default_completion(prompt=100, completion=50)]),
    }
    _, _, client, _ = make_env(tmp_path, [b1, b2], clients=clients)
    key1 = issue(client, tenant="acme")["key"]
    key2 = issue(client, tenant="other")["key"]
    assert client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(key1)).status_code == 200
    assert client.post(
        "/v1/chat/completions", json={"model": "gpt-4o-mini", "messages": []}, headers=auth_headers(key2)
    ).status_code == 200

    usage = client.get("/admin/usage", headers=ADMIN).json()
    assert usage["summary"]["requests"] == 2
    assert usage["summary"]["total_tokens"] == 1650
    assert usage["summary"]["cost_usd"] == round(0.002 + 0.0001, 8)

    by_tenant = client.get("/admin/usage", params={"group_by": "tenant"}, headers=ADMIN).json()
    assert {r["group"] for r in by_tenant["rows"]} == {"acme", "other"}

    filtered = client.get("/admin/usage", params={"tenant": "other"}, headers=ADMIN).json()
    assert filtered["summary"]["requests"] == 1
    assert filtered["items"][0]["tenant"] == "other"

    costs = client.get("/admin/costs", params={"group_by": "backend"}, headers=ADMIN).json()
    assert costs["total_cost_usd"] == round(0.0021, 8)
    by_backend = {r["group"]: r["cost_usd"] for r in costs["rows"]}
    assert by_backend["l0"] == 0.002
    assert by_backend["cloud"] == 0.0001


def test_admin_put_backends_replaces_and_refreshes_router(tmp_path):
    b1 = backend("l0", ["qwen3-0.6b"])
    clients = {"l0": FakeClient("l0"), "new": FakeClient("new")}
    _, _, client, clients = make_env(tmp_path, [b1], clients=clients)
    key = issue(client)["key"]

    current = client.get("/admin/backends", headers=ADMIN).json()["backends"]
    assert [b["name"] for b in current] == ["l0"]
    assert current[0]["has_api_key"] is False
    assert "api_key" not in current[0]

    new_payload = [
        {
            "name": "new",
            "type": "openai",
            "base_url": "http://127.0.0.1:9999/v1",
            "models": ["new-model"],
            "priority": 1,
            "price_input_per_1m_usd": 0.0,
        }
    ]
    resp = client.put("/admin/backends", json=new_payload, headers=ADMIN)
    assert resp.status_code == 200
    assert [b["name"] for b in resp.json()["backends"]] == ["new"]

    # 旧模型 404、新模型可用且路由到新后端
    assert client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(key)).status_code == 404
    r = client.post(
        "/v1/chat/completions",
        json={"model": "new-model", "messages": []},
        headers=auth_headers(key),
    )
    assert r.status_code == 200
    assert len(clients["new"].calls) == 1

    # 非法配置被拒（400）且不影响现有后端
    bad = client.put(
        "/admin/backends",
        json=[{"name": "x", "base_url": "http://x/v1", "models": []}],
        headers=ADMIN,
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_backend_config"
    dup = client.put(
        "/admin/backends",
        json=[
            {"name": "a", "base_url": "http://x/v1", "models": ["m"]},
            {"name": "a", "base_url": "http://y/v1", "models": ["m"]},
        ],
        headers=ADMIN,
    )
    assert dup.status_code == 400
    assert [b["name"] for b in client.get("/admin/backends", headers=ADMIN).json()["backends"]] == ["new"]

def test_parent_span_header_is_linked_to_l1_and_backend(tmp_path):
    b = backend("l0", ["qwen3-0.6b"])
    clients = {"l0": FakeClient("l0")}
    cfg, _, client, clients = make_env(tmp_path, [b], clients=clients)
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json=CHAT_BODY,
        headers={**auth_headers(key, trace_id="tr_parent_1"), "X-Parent-Span-Id": "sp_caller"},
    )
    assert resp.status_code == 200
    l1_span = resp.headers["X-Span-Id"]
    ev = trace_events(cfg)[0]
    assert ev["span_id"] == l1_span
    assert ev["parent_id"] == "sp_caller"
    assert clients["l0"].parent_span_ids[-1] == l1_span


# ---------------------------------------------------------------- 动态渠道管理 & Key 资产管理
def test_admin_channels_crud_ping_and_presets(tmp_path):
    existing = backend("l0", ["qwen3-0.6b"])
    clients = {
        "l0": FakeClient("l0", models=["qwen3-0.6b"]),
        "relay": FakeClient("relay", models=["relay-model"]),
    }
    _, _, client, _ = make_env(tmp_path, [existing], clients=clients)

    presets = client.get("/admin/backend-presets", headers=ADMIN).json()["presets"]
    preset_ids = {p["preset_id"] for p in presets}
    assert {"l0-local", "openai", "anthropic", "gemini", "deepseek", "openai-compat"} <= preset_ids
    assert all("notes" in p and "base_url" in p for p in presets)
    assert client.get("/admin/backend-presets").status_code == 401

    payload = {
        "name": "relay",
        "type": "openai_compat",
        "base_url": "https://relay.example.com/v1",
        "api_key": "secret-123",
        "models": ["relay-model"],
        "model_map": {"relay-model": "upstream-model"},
        "priority": 20,
        "weight": 3,
        "enabled": True,
    }
    created = client.post("/admin/backends", json=payload, headers=ADMIN)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["name"] == "relay" and body["weight"] == 3
    assert body["has_api_key"] is True and "api_key" not in body

    dup = client.post("/admin/backends", json=payload, headers=ADMIN)
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "backend_exists"

    names = [b["name"] for b in client.get("/admin/backends", headers=ADMIN).json()["backends"]]
    assert names == ["l0", "relay"]

    ping = client.post("/admin/backends/relay/test", headers=ADMIN)
    assert ping.status_code == 200
    ping_body = ping.json()
    assert ping_body["ok"] is True and ping_body["models"] == ["relay-model"]
    assert ping_body["latency_ms"] >= 0
    assert client.post("/admin/backends/missing/test", headers=ADMIN).status_code == 404

    # 部分更新：禁用后模型从 /v1/models 消失；api_key 未提供保持原值
    patched = client.patch("/admin/backends/relay", json={"enabled": False}, headers=ADMIN)
    assert patched.status_code == 200 and patched.json()["enabled"] is False
    assert patched.json()["has_api_key"] is True
    key = issue(client)["key"]
    models = [m["id"] for m in client.get("/v1/models", headers=auth_headers(key)).json()["data"]]
    assert "relay-model" not in models

    enabled = client.patch(
        "/admin/backends/relay", json={"enabled": True, "weight": 5}, headers=ADMIN
    )
    assert enabled.status_code == 200 and enabled.json()["weight"] == 5

    bad = client.patch("/admin/backends/relay", json={"weight": 0}, headers=ADMIN)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_backend_config"
    assert client.patch("/admin/backends/nope", json={"enabled": False}, headers=ADMIN).status_code == 404

    deleted = client.delete("/admin/backends/relay", headers=ADMIN)
    assert deleted.status_code == 200 and deleted.json()["deleted"] is True
    assert client.delete("/admin/backends/relay", headers=ADMIN).status_code == 404
    names = [b["name"] for b in client.get("/admin/backends", headers=ADMIN).json()["backends"]]
    assert names == ["l0"]


def test_admin_key_disable_enable_and_limit_patch(tmp_path):
    _, _, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])])
    created = issue(client, tenant="acme", tpm_limit=100, daily_cost_budget_usd=2.5)
    assert created["tpm_limit"] == 100 and created["daily_cost_budget_usd"] == 2.5
    key = created["key"]

    disabled = client.patch(f"/admin/keys/{created['id']}", json={"status": "disabled"}, headers=ADMIN)
    assert disabled.status_code == 200 and disabled.json()["status"] == "disabled"
    assert client.get("/v1/models", headers=auth_headers(key)).status_code == 401

    enabled = client.patch(f"/admin/keys/{created['id']}", json={"status": "active"}, headers=ADMIN)
    assert enabled.status_code == 200 and enabled.json()["status"] == "active"
    assert client.get("/v1/models", headers=auth_headers(key)).status_code == 200

    patched = client.patch(
        f"/admin/keys/{created['id']}",
        json={"rpm_limit": 5, "tpm_limit": 50, "daily_token_quota": 900, "daily_cost_budget_usd": 1.25},
        headers=ADMIN,
    )
    assert patched.status_code == 200
    assert patched.json()["tpm_limit"] == 50 and patched.json()["daily_cost_budget_usd"] == 1.25

    assert client.patch(f"/admin/keys/{created['id']}", json={"rpm_limit": -1}, headers=ADMIN).status_code == 400
    assert client.patch("/admin/keys/key_missing", json={"status": "disabled"}, headers=ADMIN).status_code == 404

    client.delete(f"/admin/keys/{created['id']}", headers=ADMIN)
    revoked = client.patch(f"/admin/keys/{created['id']}", json={"status": "active"}, headers=ADMIN)
    assert revoked.status_code == 409 and revoked.json()["error"]["code"] == "key_revoked"


def test_key_tpm_and_daily_cost_budget_enforced(tmp_path):
    b = backend("l0", ["qwen3-0.6b"], price_input=1000.0, price_output=1000.0)
    _, _, client, _ = make_env(tmp_path, [b])

    tpm_key = issue(client, tenant="tpm", tpm_limit=5)["key"]
    first = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(tpm_key))
    assert first.status_code == 200
    second = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(tpm_key))
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "tpm_limit_exceeded"

    budget_key = issue(client, tenant="budget", daily_cost_budget_usd=0.000001)["key"]
    ok = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(budget_key))
    assert ok.status_code == 200
    blocked = client.post("/v1/chat/completions", json=CHAT_BODY, headers=auth_headers(budget_key))
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "budget_exceeded"


def test_admin_routing_read_and_patch(tmp_path):
    _, _, client, _ = make_env(tmp_path, [backend("l0", ["qwen3-0.6b"])])
    routing = client.get("/admin/routing", headers=ADMIN).json()
    assert routing["allowed_fails"] == 3 and routing["max_attempts"] == 2
    assert routing["cooldown_s"] == 60 and "l0" in routing["healthy_backends"]

    patched = client.patch(
        "/admin/routing", json={"max_attempts": 3, "allowed_fails": 5, "cooldown_s": 30}, headers=ADMIN
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["max_attempts"] == 3 and body["allowed_fails"] == 5 and body["cooldown_s"] == 30

    bad = client.patch("/admin/routing", json={"max_attempts": 0}, headers=ADMIN)
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_routing_config"
