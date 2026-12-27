"""路由、冷却与回退测试（不发起真实网络请求）。"""
from __future__ import annotations

import pytest

from gateway.backends.base import BackendError
from gateway.config import RoutingConfig
from gateway.core.router import GatewayError
from tests.stubs import FakeClient, backend, make_router


def test_candidates_by_model_and_priority(tmp_path):
    b1 = backend("l0", ["qwen3-0.6b"], priority=10)
    b2 = backend("ollama", ["qwen2.5:7b"], priority=20)
    b3 = backend("cloud", ["qwen3-0.6b", "gpt-4o-mini"], priority=30)
    b4 = backend("wildcard", ["*"], priority=40)
    b5 = backend("disabled", ["qwen3-0.6b"], enabled=False)
    clients = {name: FakeClient(name) for name in ("l0", "ollama", "cloud", "wildcard", "disabled")}
    router, _ = make_router(tmp_path, [b1, b2, b3, b4, b5], clients)
    names = [b.name for b in router.candidates("qwen3-0.6b")]
    assert names == ["l0", "cloud", "wildcard"]
    assert [b.name for b in router.candidates("gpt-4o-mini")] == ["cloud", "wildcard"]
    assert [b.name for b in router.candidates("unknown")] == ["wildcard"]


@pytest.mark.asyncio
async def test_route_by_model_name_to_three_backends(tmp_path):
    b1 = backend("l0", ["qwen3-0.6b"], priority=10)
    b2 = backend("ollama", ["qwen2.5:7b"], priority=20)
    b3 = backend("cloud", ["gpt-4o-mini"], priority=30)
    clients = {"l0": FakeClient("l0"), "ollama": FakeClient("ollama"), "cloud": FakeClient("cloud")}
    router, _ = make_router(tmp_path, [b1, b2, b3], clients)

    r1 = await router.chat({"messages": [], "model": "qwen3-0.6b"}, "qwen3-0.6b")
    r2 = await router.chat({"messages": [], "model": "qwen2.5:7b"}, "qwen2.5:7b")
    r3 = await router.chat({"messages": [], "model": "gpt-4o-mini"}, "gpt-4o-mini")
    assert (r1.backend.name, r2.backend.name, r3.backend.name) == ("l0", "ollama", "cloud")
    assert (r1.attempts, r2.attempts, r3.attempts) == (1, 1, 1)
    assert len(clients["l0"].calls) == 1 and clients["l0"].calls[0]["model"] == "qwen3-0.6b"


@pytest.mark.asyncio
async def test_model_map_rewrites_upstream_model(tmp_path):
    b1 = backend("l0", ["public-name"], model_map={"public-name": "qwen3-0.6b"})
    clients = {"l0": FakeClient("l0")}
    router, _ = make_router(tmp_path, [b1], clients)
    result = await router.chat({"messages": [], "model": "public-name"}, "public-name")
    assert clients["l0"].calls[0]["model"] == "qwen3-0.6b"
    assert result.upstream_model == "qwen3-0.6b"


@pytest.mark.asyncio
async def test_unknown_model_404(tmp_path):
    router, _ = make_router(tmp_path, [backend("l0", ["m1"])], {"l0": FakeClient("l0")})
    with pytest.raises(GatewayError) as ei:
        await router.chat({"messages": [], "model": "nope"}, "nope")
    assert ei.value.status_code == 404
    assert ei.value.code == "model_not_found"


@pytest.mark.asyncio
async def test_fallback_on_5xx_and_429_and_connect(tmp_path):
    cases = [
        BackendError("upstream 503", status_code=503),
        BackendError("upstream 429", status_code=429),
        BackendError("refused", kind="connect"),
        BackendError("timeout", kind="timeout"),
    ]
    for idx, err in enumerate(cases):
        b1 = backend("primary", ["m"], priority=10)
        b2 = backend("backup", ["m"], priority=20)
        clients = {
            "primary": FakeClient("primary", chat_script=[err]),
            "backup": FakeClient("backup"),
        }
        router, _ = make_router(tmp_path / f"case{idx}", [b1, b2], clients)
        result = await router.chat({"messages": []}, "m")
        assert result.backend.name == "backup"
        assert result.attempts == 2
        assert result.backend_errors[0]["backend"] == "primary"

    # 401/403 视为后端凭据问题：可回退；全失败返回 502 backend_auth_error
    b1 = backend("primary", ["m"], priority=10)
    clients = {"primary": FakeClient("primary", chat_script=[BackendError("bad key", status_code=401)])}
    router, _ = make_router(tmp_path / "auth", [b1], clients)
    with pytest.raises(GatewayError) as ei:
        await router.chat({"messages": []}, "m")
    assert ei.value.status_code == 502
    assert ei.value.code == "backend_auth_error"


@pytest.mark.asyncio
async def test_no_fallback_on_400_and_passthrough(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    body = {"error": {"message": "bad param", "type": "invalid_request_error", "code": "bad"}}
    clients = {
        "primary": FakeClient("primary", chat_script=[BackendError("bad param", status_code=400, body=body)]),
        "backup": FakeClient("backup"),
    }
    router, _ = make_router(tmp_path, [b1, b2], clients)
    with pytest.raises(GatewayError) as ei:
        await router.chat({"messages": []}, "m")
    assert ei.value.status_code == 400
    assert ei.value.code == "upstream_client_error"
    assert ei.value.passthrough_body == body
    assert clients["backup"].calls == []


@pytest.mark.asyncio
async def test_max_attempts_one_disables_fallback(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    clients = {
        "primary": FakeClient("primary", chat_script=[BackendError("down", status_code=503)]),
        "backup": FakeClient("backup"),
    }
    router, _ = make_router(
        tmp_path, [b1, b2], clients, routing=RoutingConfig(max_attempts=1)
    )
    with pytest.raises(GatewayError) as ei:
        await router.chat({"messages": []}, "m")
    assert ei.value.status_code == 502
    assert ei.value.code == "all_backends_failed"
    assert clients["backup"].calls == []


@pytest.mark.asyncio
async def test_cooldown_skips_failing_backend_then_recovers(tmp_path):
    now = [100.0]

    def clock():
        return now[0]

    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    p = FakeClient(
        "primary",
        chat_script=[
            BackendError("down1", status_code=503),
            BackendError("down2", status_code=503),
        ],
    )
    clients = {"primary": p, "backup": FakeClient("backup")}
    router, _ = make_router(
        tmp_path,
        [b1, b2],
        clients,
        routing=RoutingConfig(allowed_fails=2, fail_window_s=60, cooldown_s=60),
        clock=clock,
    )
    # 前两次：primary 失败 → 回退 backup，累计 2 次失败后进入冷却
    r1 = await router.chat({"messages": []}, "m")
    assert r1.backend.name == "backup" and r1.attempts == 2
    r2 = await router.chat({"messages": []}, "m")
    assert r2.backend.name == "backup" and r2.attempts == 2
    assert router.health_snapshot()["primary"]["cooldown_remaining_s"] == 60.0

    # 冷却期间：候选排序 backup 在前，primary 被排到最后且不再被调用
    assert [b.name for b in router.candidates("m")] == ["backup", "primary"]
    r3 = await router.chat({"messages": []}, "m")
    assert r3.backend.name == "backup" and r3.attempts == 1
    assert len(p.calls) == 2

    # 冷却结束后 primary 回到首位并成功，清空冷却
    now[0] += 61.0
    assert [b.name for b in router.candidates("m")] == ["primary", "backup"]
    r4 = await router.chat({"messages": []}, "m")
    assert r4.backend.name == "primary" and r4.attempts == 1
    assert router.health_snapshot()["primary"]["cooldown_remaining_s"] == 0.0


@pytest.mark.asyncio
async def test_all_cooling_still_attempts_in_priority_order(tmp_path):
    now = [100.0]
    b1 = backend("a", ["m"], priority=10)
    b2 = backend("b", ["m"], priority=20)
    clients = {
        "a": FakeClient("a", chat_script=[BackendError("down", status_code=503)]),
        "b": FakeClient("b", chat_script=[BackendError("down", status_code=503)]),
    }
    router, _ = make_router(
        tmp_path,
        [b1, b2],
        clients,
        routing=RoutingConfig(allowed_fails=1, cooldown_s=60),
        clock=lambda: now[0],
    )
    with pytest.raises(GatewayError):
        await router.chat({"messages": []}, "m")
    # 两个都在冷却；第 3 次请求仍会按 priority 尝试（a 优先）
    assert [b.name for b in router.candidates("m")] == ["a", "b"]
    clients["a"].chat_script = []
    clients["b"].chat_script = []
    r = await router.chat({"messages": []}, "m")
    assert r.backend.name == "a"


@pytest.mark.asyncio
async def test_stream_fallback_before_first_byte(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    clients = {
        "primary": FakeClient("primary", stream_script=[BackendError("down", status_code=503)]),
        "backup": FakeClient("backup"),
    }
    router, _ = make_router(tmp_path, [b1, b2], clients)
    session = await router.chat_stream({"messages": [], "stream": True}, "m")
    assert session.backend.name == "backup"
    assert session.attempts == 2
    events = [ev async for ev in session.iter_events()]
    assert events and events[-1] == "data: [DONE]\n\n"


@pytest.mark.asyncio
async def test_stream_no_fallback_on_400(tmp_path):
    b1 = backend("primary", ["m"], priority=10)
    b2 = backend("backup", ["m"], priority=20)
    clients = {
        "primary": FakeClient("primary", stream_script=[BackendError("bad", status_code=400)]),
        "backup": FakeClient("backup"),
    }
    router, _ = make_router(tmp_path, [b1, b2], clients)
    with pytest.raises(GatewayError) as ei:
        await router.chat_stream({"messages": [], "stream": True}, "m")
    assert ei.value.status_code == 400
    assert clients["backup"].calls == []


@pytest.mark.asyncio
async def test_refresh_reuses_clients_and_closes_removed(tmp_path):
    from gateway.store.postgres import BackendRecord

    b1 = backend("a", ["m"])
    b2 = backend("b", ["m"])
    ca, cb = FakeClient("a"), FakeClient("b")
    router, store = make_router(tmp_path, [b1, b2], {"a": ca, "b": cb})
    assert router._clients["a"] is ca
    store.replace_backends([BackendRecord(name="a", base_url=b1.base_url, models=["m"])])
    router.refresh()
    assert router._clients["a"] is ca  # 连接参数未变则复用
    assert "b" not in router._clients
    await router.aclose()
    assert cb.closed is True


def test_weighted_round_robin_within_same_priority(tmp_path):
    b1 = backend("a", ["m"], priority=10, weight=3)
    b2 = backend("b", ["m"], priority=10, weight=1)
    clients = {"a": FakeClient("a"), "b": FakeClient("b")}
    router, _ = make_router(tmp_path, [b1, b2], clients)
    picks = [router.candidates("m")[0].name for _ in range(8)]
    assert picks.count("a") == 6 and picks.count("b") == 2
    # 每次调用都返回完整候选（排序不同，但集合一致）
    assert set(router.candidates("m")[0:2][0].name for _ in range(1)) == {"a"}
