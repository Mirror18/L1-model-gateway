"""SQLite Store 测试：建表、后端 seed/替换、Key CRUD、usage 查询与聚合。"""
from __future__ import annotations

import pytest

from gateway.config import BackendConfig
from gateway.store.sqlite import ApiKeyRecord, BackendRecord, Store, UsageRecord, utc_day_start_iso


@pytest.fixture()
def store(tmp_path):
    s = Store(str(tmp_path / "gateway.db"))
    s.init_schema()
    return s


def _backend(name="b1", priority=10, models=("m1",)):
    return BackendConfig(
        name=name,
        base_url="http://127.0.0.1:1/v1",
        models=list(models),
        priority=priority,
    )


def test_init_schema_idempotent(tmp_path):
    s = Store(str(tmp_path / "gateway.db"))
    s.init_schema()
    s.init_schema()
    assert s.list_backends() == []


def test_seed_backends_only_inserts_missing(store):
    assert store.seed_backends([_backend("b1"), _backend("b2", priority=20)]) == 2
    assert store.seed_backends([_backend("b1", priority=99)]) == 0
    backends = store.list_backends()
    assert [b.name for b in backends] == ["b1", "b2"]
    assert backends[0].priority == 10  # 已存在不被覆盖


def test_replace_backends_atomic(store):
    store.seed_backends([_backend("old")])
    rec = BackendRecord(
        name="new",
        base_url="http://127.0.0.1:2/v1",
        models=["m"],
        model_map={"m": "up"},
        priority=5,
    )
    store.replace_backends([rec])
    backends = store.list_backends()
    assert [b.name for b in backends] == ["new"]
    assert backends[0].model_map == {"m": "up"}


def test_key_crud_and_revoke(store):
    rec = ApiKeyRecord(
        id="key_1",
        key_hash="h1",
        prefix="sk-aic-aaaa",
        tenant="t1",
        rpm_limit=10,
        daily_token_quota=1000,
    )
    store.create_key(rec)
    assert rec.created_at  # 自动填充
    got = store.get_key_by_hash("h1")
    assert got is not None and got.id == "key_1"
    assert got.public_dict()["id"] == "key_1"
    assert "key_hash" not in got.public_dict()
    assert [k.id for k in store.list_keys()] == ["key_1"]
    assert [k.id for k in store.list_keys(tenant="other")] == []
    assert store.revoke_key("key_1") is True
    assert store.revoke_key("key_1") is True  # 幂等
    assert store.revoke_key("missing") is False
    revoked = store.get_key_by_id("key_1")
    assert revoked.status == "revoked" and revoked.revoked_at


def test_usage_insert_query_summary_aggregate(store):
    base = dict(
        trace_id="tr_1",
        key_id="key_1",
        tenant="t1",
        requested_model="public",
        upstream_model="up",
        backend="l0-local",
        ts="2026-12-26T10:00:00Z",
    )
    store.insert_usage(
        UsageRecord(**base, prompt_tokens=100, completion_tokens=50, cost_usd=0.001, attempts=1)
    )
    store.insert_usage(
        UsageRecord(
            **{**base, "trace_id": "tr_2", "ts": "2026-12-26T11:00:00Z", "backend": "cloud"},
            prompt_tokens=10,
            completion_tokens=20,
            cost_usd=0.002,
            attempts=2,
            status="error",
            error="boom",
        )
    )
    assert store.sum_tokens_since("key_1", "2026-12-26T00:00:00Z") == 180
    assert store.sum_tokens_since("key_1", "2026-12-27T00:00:00Z") == 0

    items = store.query_usage(key_id="key_1")
    assert len(items) == 2
    assert items[0].trace_id == "tr_2"  # 倒序
    assert store.query_usage(backend="cloud")[0].error == "boom"

    summary = store.usage_summary(tenant="t1")
    assert summary["requests"] == 2
    assert summary["prompt_tokens"] == 110
    assert summary["completion_tokens"] == 70
    assert summary["total_tokens"] == 180
    assert summary["cost_usd"] == pytest.approx(0.003)
    assert summary["errors"] == 1

    by_backend = store.aggregate_usage(group_by="backend")
    assert [r["group"] for r in by_backend] == ["cloud", "l0-local"]
    by_day = store.aggregate_usage(group_by="day", tenant="t1")
    assert by_day[0]["group"] == "2026-12-26"
    assert by_day[0]["total_tokens"] == 180
    assert store.query_usage(since="2026-12-26T10:30:00Z")[0].trace_id == "tr_2"
    with pytest.raises(ValueError):
        store.aggregate_usage(group_by="bogus")


def test_day_start_iso():
    assert utc_day_start_iso("2026-12-26") == "2026-12-26T00:00:00Z"
    assert utc_day_start_iso().endswith("T00:00:00Z")
