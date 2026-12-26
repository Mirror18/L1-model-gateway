"""限流与配额预扣：每 Key RPM 滑动窗口 + 当日 token 配额在途预留。"""
from __future__ import annotations

import time
from collections import deque
from typing import Callable


class RateLimiter:
    """单进程内存限流器。限额 <= 0 视为不限（借鉴 one-api UnlimitedQuota）。"""

    def __init__(
        self,
        *,
        rpm_window_s: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rpm_window_s = float(rpm_window_s)
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        # key_id -> (utc_day, reserved_tokens)
        self._reserved: dict[str, tuple[str, int]] = {}

    # ---------------------------------------------------------------- RPM
    def check_rpm(self, key_id: str, limit: int) -> tuple[bool, float]:
        """滑动窗口检查每分钟请求数。返回 (是否允许, 建议 Retry-After 秒)。

        允许时记一次命中；拒绝时不记录。
        """
        if limit <= 0:
            return True, 0.0
        now = self._clock()
        hits = self._hits.setdefault(key_id, deque())
        cutoff = now - self.rpm_window_s
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = max(0.0, hits[0] + self.rpm_window_s - now)
            return False, retry_after
        hits.append(now)
        return True, 0.0

    # ---------------------------------------------------------------- 配额预扣
    def _in_flight(self, key_id: str, today: str) -> int:
        entry = self._reserved.get(key_id)
        if entry is None or entry[0] != today:
            return 0
        return entry[1]

    def in_flight(self, key_id: str, today: str) -> int:
        """当前在途预扣 token 数（测试/排障用）。"""
        return self._in_flight(key_id, today)

    def reserve_quota(
        self,
        key_id: str,
        *,
        quota: int,
        used_today: int,
        reserve_tokens: int,
        today: str,
    ) -> tuple[bool, int]:
        """请求前预扣在途 token。

        校验 used_today + 在途预扣 + 本次预扣 > quota 则拒绝。
        本次预扣 = min(reserve_tokens, quota)，且 >= 1。返回 (是否允许, 实际预扣数)。
        """
        if quota <= 0:
            return True, 0
        amount = max(1, min(reserve_tokens, quota))
        in_flight = self._in_flight(key_id, today)
        if used_today + in_flight + amount > quota:
            return False, 0
        self._reserved[key_id] = (today, in_flight + amount)
        return True, amount

    def release_quota(self, key_id: str, amount: int, today: str) -> None:
        """请求结束（成功或失败）释放预扣。"""
        if amount <= 0:
            return
        entry = self._reserved.get(key_id)
        if entry is None or entry[0] != today:
            return
        remaining = max(0, entry[1] - amount)
        if remaining == 0:
            self._reserved.pop(key_id, None)
        else:
            self._reserved[key_id] = (today, remaining)
