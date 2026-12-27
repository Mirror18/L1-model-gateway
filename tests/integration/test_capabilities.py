"""L1 新增模型能力端点的集成测试：/v1/embeddings、/v1/rerank、/v1/count_tokens、/v1/models 元数据、上下文窗口拦截。"""
from __future__ import annotations

from pathlib import Path

from gateway.config import GatewayConfig
from tests.stubs import backend, default_completion
from tests.integration.test_api import ADMIN, auth_headers, issue, make_env, trace_events


# ---------------------------------------------------------------- /v1/models 元数据
def test_models_carry_type_and_capabilities(tmp_path: Path):
    b = backend(
        "l0",
        ["qwen3-0.6b", "qwen3-embedding"],
        context_window=12288,
        max_output_tokens=4096,
        model_types={"qwen3-embedding": "embedding"},
    )
    _, _, client, _ = make_env(tmp_path, [b])
    key = issue(client)["key"]
    data = client.get("/v1/models", headers=auth_headers(key)).json()["data"]
    by_id = {m["id"]: m for m in data}
    assert by_id["qwen3-0.6b"]["type"] == "chat"
    assert by_id["qwen3-0.6b"]["context_length"] == 12288
    assert by_id["qwen3-0.6b"]["max_output_tokens"] == 4096
    assert by_id["qwen3-embedding"]["type"] == "embedding"
    assert by_id["qwen3-embedding"]["context_length"] == 12288


# ---------------------------------------------------------------- /v1/embeddings
def test_embeddings_requires_auth_and_routes_by_kind(tmp_path: Path):
    b_embed = backend(
        "embed", ["qwen3-embedding"], priority=10, model_types={"qwen3-embedding": "embedding"}
    )
    b_chat = backend("chat", ["qwen3-0.6b"], priority=20)
    cfg, _, client, clients = make_env(tmp_path, [b_embed, b_chat])
    key = issue(client)["key"]

    assert client.post("/v1/embeddings", json={"model": "qwen3-embedding", "input": "x"}).status_code == 401

    resp = client.post(
        "/v1/embeddings",
        json={"model": "qwen3-embedding", "input": ["a", "b"]},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["object"] == "list"
    assert [d["index"] for d in body["data"]] == [0, 1]
    assert len(body["data"][0]["embedding"]) == 3
    # 只选中 embedding 后端，chat 后端未被调用
    assert clients["embed"].calls and not clients["chat"].calls
    assert resp.headers["x-cost-usd"] == "0.00000000"


def test_embeddings_unknown_model_returns_404(tmp_path: Path):
    _, _, client, _ = make_env(tmp_path, [backend("chat", ["qwen3-0.6b"])])
    key = issue(client)["key"]
    resp = client.post(
        "/v1/embeddings",
        json={"model": "nope", "input": "x"},
        headers=auth_headers(key),
    )
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "model_not_found"


def test_embeddings_records_usage_with_endpoint_kind(tmp_path: Path):
    b = backend("embed", ["e1"], model_types={"e1": "embedding"})
    cfg, _, client, _ = make_env(tmp_path, [b])
    key = issue(client)["key"]
    client.post("/v1/embeddings", json={"model": "e1", "input": ["a", "b"]}, headers=auth_headers(key))
    rows = client.get("/admin/usage", headers=ADMIN).json()["items"]
    assert rows and rows[0]["endpoint"] == "embedding"
    events = trace_events(cfg)
    assert events and events[-1]["attrs"]["endpoint"] == "embedding"


# ---------------------------------------------------------------- /v1/rerank
def test_rerank_returns_normalized_results(tmp_path: Path):
    b = backend("rr", ["rerank-1"], model_types={"rerank-1": "rerank"})
    _, _, client, _ = make_env(tmp_path, [b])
    key = issue(client)["key"]
    resp = client.post(
        "/v1/rerank",
        json={"model": "rerank-1", "query": "q", "documents": ["d1", "d2"]},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200, resp.text
    results = resp.json()["results"]
    assert [r["index"] for r in results] == [0, 1]
    assert all("relevance_score" in r for r in results)


# ---------------------------------------------------------------- /v1/count_tokens
def test_count_tokens_forwarded_to_backend(tmp_path: Path):
    b = backend("l0", ["qwen3-0.6b"])
    _, _, client, clients = make_env(tmp_path, [b])
    # 默认 stub 对 /count_tokens 返回 chat completion，这里给一个明确的 token 响应
    clients["l0"].chat_script.append({"model": "qwen3-0.6b", "input_tokens": 42})
    key = issue(client)["key"]
    resp = client.post(
        "/v1/count_tokens",
        json={"model": "qwen3-0.6b", "input": ["hello world"]},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["input_tokens"] == 42
    assert body["estimated"] is False


def test_count_tokens_degrades_with_log_and_marker(tmp_path: Path, caplog):
    b = backend("l0", ["qwen3-0.6b"])
    _, _, client, clients = make_env(tmp_path, [b])
    from gateway.backends.base import BackendError

    clients["l0"].chat_script.append(
        BackendError("not found", status_code=404, kind="protocol", retryable=False)
    )
    key = issue(client)["key"]
    with caplog.at_level("WARNING"):
        resp = client.post(
            "/v1/count_tokens",
            json={"model": "qwen3-0.6b", "input": ["hello world"]},
            headers=auth_headers(key),
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["estimated"] is True
    assert body["degraded"][0]["component"] == "count_tokens"
    assert "degrade event=degrade" in caplog.text


# ---------------------------------------------------------------- 上下文窗口拦截
def test_chat_rejects_when_prompt_exceeds_context_window(tmp_path: Path):
    b = backend("l0", ["qwen3-0.6b"], context_window=20, max_output_tokens=10)
    _, _, client, _ = make_env(tmp_path, [b])
    key = issue(client)["key"]
    long_prompt = "x" * 200
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": long_prompt}]},
        headers=auth_headers(key),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "context_length_exceeded"


def test_chat_within_context_window_passes(tmp_path: Path):
    b = backend("l0", ["qwen3-0.6b"], context_window=4096)
    _, _, client, _ = make_env(tmp_path, [b])
    key = issue(client)["key"]
    resp = client.post(
        "/v1/chat/completions",
        json={"model": "qwen3-0.6b", "messages": [{"role": "user", "content": "hi"}]},
        headers=auth_headers(key),
    )
    assert resp.status_code == 200, resp.text
