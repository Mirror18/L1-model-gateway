"""限流与配额预扣测试（注入时钟，确定性可复现）。"""
from __future__ import annotations

from gateway.core.ratelimit import RateLimiter
from tests.conftest import TEST_REDIS_URL


def test_rpm_sliding_window_and_retry_after():
    now = [100.0]
    limiter = RateLimiter(redis_url=TEST_REDIS_URL, rpm_window_s=60, clock=lambda: now[0])
    assert limiter.check_rpm("k1", 2) == (True, 0.0)
    now[0] = 110.0
    assert limiter.check_rpm("k1", 2) == (True, 0.0)
    ok, retry_after = limiter.check_rpm("k1", 2)
    assert ok is False
    assert retry_after == 50.0  # 第一条命中 100.0 + 60 - 110.0
    # 第一条过期后恢复
    now[0] = 160.001
    assert limiter.check_rpm("k1", 2) == (True, 0.0)
    # 不同 Key 互不影响
    assert limiter.check_rpm("k2", 1) == (True, 0.0)


def test_rpm_limit_zero_means_unlimited():
    limiter = RateLimiter(redis_url=TEST_REDIS_URL, rpm_window_s=60, clock=lambda: 1.0)
    for _ in range(100):
        assert limiter.check_rpm("k1", 0) == (True, 0.0)


def test_quota_reserve_prevents_concurrent_oversell():
    limiter = RateLimiter(redis_url=TEST_REDIS_URL, clock=lambda: 0.0)
    today = "2026-12-26"
    # 配额 1000，已用 0：两个并发请求各预扣 600，第二个必须被拒
    ok1, amt1 = limiter.reserve_quota(
        "k1", quota=1000, used_today=0, reserve_tokens=600, today=today
    )
    assert ok1 is True and amt1 == 600
    ok2, amt2 = limiter.reserve_quota(
        "k1", quota=1000, used_today=0, reserve_tokens=600, today=today
    )
    assert ok2 is False and amt2 == 0
    # 释放后可再次预扣
    limiter.release_quota("k1", amt1, today)
    assert limiter.in_flight("k1", today) == 0
    ok3, _ = limiter.reserve_quota(
        "k1", quota=1000, used_today=0, reserve_tokens=600, today=today
    )
    assert ok3 is True


def test_quota_reserve_clamped_and_day_rollover():
    limiter = RateLimiter(redis_url=TEST_REDIS_URL, clock=lambda: 0.0)
    today = "2026-12-26"
    # reserve 大于配额时按配额预扣，仍可放行第一个请求
    ok, amt = limiter.reserve_quota(
        "k1", quota=100, used_today=0, reserve_tokens=512, today=today
    )
    assert ok is True and amt == 100
    ok2, _ = limiter.reserve_quota(
        "k1", quota=100, used_today=0, reserve_tokens=512, today=today
    )
    assert ok2 is False
    # 跨日：旧的在途预扣自动失效
    ok3, amt3 = limiter.reserve_quota(
        "k1", quota=100, used_today=0, reserve_tokens=100, today="2026-12-27"
    )
    assert ok3 is True and amt3 == 100
    # 已达配额被拒
    ok4, _ = limiter.reserve_quota(
        "k1", quota=100, used_today=100, reserve_tokens=10, today="2026-12-27"
    )
    assert ok4 is False


def test_quota_zero_means_unlimited():
    limiter = RateLimiter(redis_url=TEST_REDIS_URL, clock=lambda: 0.0)
    ok, amt = limiter.reserve_quota(
        "k1", quota=0, used_today=999999, reserve_tokens=512, today="2026-12-26"
    )
    assert ok is True and amt == 0
