"""限流与配额预扣（Redis 共享状态）：每 Key RPM 滑动窗口 + 当日 token 配额在途预留。

兜底政策：**硬失败**。Redis 不可用时抛出 RateLimitUnavailableError（上层转 503），
不静默放开限流，也不回落本地内存计数（避免多实例口径分裂）。
"""
from __future__ import annotations

import time
import uuid
from typing import Callable

import redis


_RPM_LUA = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', now - window)
local count = redis.call('ZCARD', key)
if count >= limit then
  local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
  local retry = 0
  if oldest[2] then
    retry = tonumber(oldest[2]) + window - now
    if retry < 0 then retry = 0 end
  end
  return {0, tostring(retry)}
end
redis.call('ZADD', key, now, member)
redis.call('PEXPIRE', key, math.ceil(window * 1000) + 1000)
return {1, '0'}
"""

_RESERVE_LUA = """
local key = KEYS[1]
local quota = tonumber(ARGV[1])
local used = tonumber(ARGV[2])
local amount = tonumber(ARGV[3])
if quota <= 0 then
  return {1, 0}
end
local reserved = tonumber(redis.call('HGET', key, 'reserved') or '0')
if used + reserved + amount > quota then
  return {0, 0}
end
redis.call('HINCRBY', key, 'reserved', amount)
redis.call('EXPIRE', key, 172800)
return {1, amount}
"""

_RELEASE_LUA = """
local key = KEYS[1]
local amount = tonumber(ARGV[1])
local reserved = tonumber(redis.call('HGET', key, 'reserved') or '0')
if reserved <= 0 then
  return 0
end
local remaining = reserved - amount
if remaining <= 0 then
  redis.call('HDEL', key, 'reserved')
  return 0
end
redis.call('HSET', key, 'reserved', remaining)
return remaining
"""


class RateLimitUnavailableError(RuntimeError):
    """Redis 限流/配额存储不可用（硬失败，不静默兜底）。"""


class RateLimiter:
    """基于 Redis 的跨进程限流器；限额 <= 0 视为不限。"""

    def __init__(
        self,
        *,
        redis_url: str = "redis://127.0.0.1:6379/0",
        rpm_window_s: float = 60.0,
        clock: Callable[[], float] = time.time,
        prefix: str = "aicoding:l1",
        client: redis.Redis | None = None,
    ) -> None:
        self.rpm_window_s = float(rpm_window_s)
        self._clock = clock
        self._prefix = prefix
        self._redis = client or redis.Redis.from_url(
            redis_url, decode_responses=True, socket_connect_timeout=3, socket_timeout=3
        )
        self._rpm_script = self._redis.register_script(_RPM_LUA)
        self._reserve_script = self._redis.register_script(_RESERVE_LUA)
        self._release_script = self._redis.register_script(_RELEASE_LUA)

    def close(self) -> None:
        try:
            self._redis.close()
        except Exception:
            pass

    def _rpm_key(self, key_id: str) -> str:
        return f"{self._prefix}:rpm:{key_id}"

    def _quota_key(self, key_id: str, today: str) -> str:
        return f"{self._prefix}:quota:{key_id}:{today}"

    # ---------------------------------------------------------------- RPM
    def check_rpm(self, key_id: str, limit: int) -> tuple[bool, float]:
        """滑动窗口检查每分钟请求数。返回 (是否允许, 建议 Retry-After 秒)。"""
        if limit <= 0:
            return True, 0.0
        now = float(self._clock())
        member = f"{now}:{uuid.uuid4().hex}"
        try:
            allowed, retry_after = self._rpm_script(
                keys=[self._rpm_key(key_id)],
                args=[now, self.rpm_window_s, limit, member],
            )
        except Exception as exc:  # noqa: BLE001 - 硬失败：Redis 不可用不得放开限流
            raise RateLimitUnavailableError(
                f"event=degrade component=ratelimit reason=redis_unavailable action=hard_fail: {exc}"
            ) from exc
        return bool(int(allowed)), max(0.0, float(retry_after))

    # ---------------------------------------------------------------- 配额预扣
    def in_flight(self, key_id: str, today: str) -> int:
        """当前在途预扣 token 数（测试/排障用）。"""
        raw = self._redis.hget(self._quota_key(key_id, today), "reserved")
        return int(raw or 0)

    def reserve_quota(
        self,
        key_id: str,
        *,
        quota: int,
        used_today: int,
        reserve_tokens: int,
        today: str,
    ) -> tuple[bool, int]:
        """请求前原子预扣在途 token。"""
        if quota <= 0:
            return True, 0
        amount = max(1, min(reserve_tokens, quota))
        try:
            allowed, reserved = self._reserve_script(
                keys=[self._quota_key(key_id, today)],
                args=[quota, used_today, amount],
            )
        except Exception as exc:  # noqa: BLE001 - 硬失败
            raise RateLimitUnavailableError(
                f"event=degrade component=quota_reserve reason=redis_unavailable action=hard_fail: {exc}"
            ) from exc
        return bool(int(allowed)), int(reserved)

    def release_quota(self, key_id: str, amount: int, today: str) -> None:
        """请求结束（成功或失败）释放预扣（释放失败仅告警，不影响已返回的响应）。"""
        if amount <= 0:
            return
        import logging

        try:
            self._release_script(
                keys=[self._quota_key(key_id, today)],
                args=[amount],
            )
        except Exception as exc:  # noqa: BLE001 - 释放失败只告警（不改变已发出的响应）
            logging.getLogger(__name__).warning(
                "event=degrade component=quota_release reason=redis_unavailable "
                "fallback=ignore amount=%s key_id=%s error=%s",
                amount, key_id, str(exc)[:200],
            )
