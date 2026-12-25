"""有界进程内令牌桶限流器。"""

import math
import threading
import time


class InMemoryTokenBucketRateLimiter:
    """按客户端地址限流；容量有界，避免攻击者制造无限状态。"""

    def __init__(
        self,
        *,
        requests_per_window=120,
        window_seconds=60.0,
        max_clients=10_000,
        clock=None,
    ):
        if (
            isinstance(requests_per_window, bool)
            or not isinstance(requests_per_window, int)
            or not 1 <= requests_per_window <= 100_000
        ):
            raise ValueError("每窗口请求上限必须在1到100000之间")
        try:
            window = float(window_seconds)
        except (TypeError, ValueError, OverflowError):
            window = math.nan
        if (
            isinstance(window_seconds, bool)
            or not math.isfinite(window)
            or not 0.1 <= window <= 3600
        ):
            raise ValueError("限流窗口必须在0.1到3600秒之间")
        if (
            isinstance(max_clients, bool)
            or not isinstance(max_clients, int)
            or not 1 <= max_clients <= 100_000
        ):
            raise ValueError("限流客户端缓存上限必须在1到100000之间")
        self.capacity = float(requests_per_window)
        self.window_seconds = window
        self.refill_per_second = self.capacity / window
        self.max_clients = max_clients
        self._clock = clock or time.monotonic
        self._buckets = {}
        self._lock = threading.Lock()

    def allow(self, client_key):
        """返回(是否允许, 建议等待秒数)。"""
        if not isinstance(client_key, str) or not client_key:
            client_key = "unknown"
        now = float(self._clock())
        if not math.isfinite(now):
            return False, self.window_seconds
        with self._lock:
            bucket = self._buckets.get(client_key)
            if bucket is None:
                expired = [
                    key for key, (_, last_seen) in self._buckets.items()
                    if now - last_seen >= self.window_seconds
                ]
                for key in expired:
                    del self._buckets[key]
                if len(self._buckets) >= self.max_clients:
                    return False, self.window_seconds
                tokens = self.capacity
                last_seen = now
            else:
                tokens, last_seen = bucket
                elapsed = max(0.0, now - last_seen)
                tokens = min(
                    self.capacity,
                    tokens + elapsed * self.refill_per_second,
                )
                last_seen = max(last_seen, now)

            if tokens >= 1.0:
                self._buckets[client_key] = (tokens - 1.0, last_seen)
                return True, 0.0

            self._buckets[client_key] = (tokens, last_seen)
            retry_after = (1.0 - tokens) / self.refill_per_second
            return False, max(0.0, retry_after)
