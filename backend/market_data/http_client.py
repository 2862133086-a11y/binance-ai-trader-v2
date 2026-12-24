"""公开行情 HTTP 请求的有界重试、进程级权重预算与熔断保护。"""

import json
from collections import deque
from email.utils import parsedate_to_datetime
import math
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse


MAX_RETRIES = 2
MAX_RETRY_AFTER_SECONDS = 5.0
BACKOFF_BASE_SECONDS = 0.25


def estimate_binance_request_weight(url):
    """按已知 Binance 公共行情端点估算权重；未知端点保守按 1 计。"""
    if hasattr(url, "get_full_url"):
        url = url.get_full_url()
    if not isinstance(url, str):
        return 1
    parsed = urlparse(url)
    path = parsed.path
    query = parse_qs(parsed.query)
    has_symbol = bool(query.get("symbol"))
    if path.endswith("/fapi/v1/depth"):
        try:
            limit = int(query.get("limit", ["100"])[0])
        except (TypeError, ValueError):
            return 20
        if limit <= 100:
            return 5 if limit > 50 else 2
        if limit <= 500:
            return 10
        return 20
    if path.endswith("/fapi/v1/ticker/24hr"):
        return 1 if has_symbol else 40
    if path.endswith("/api/v3/ticker/price"):
        return 2 if has_symbol else 4
    if path.endswith("/fapi/v1/ticker/price"):
        return 1
    if path.endswith("/fapi/v1/klines"):
        try:
            limit = int(query.get("limit", ["500"])[0])
        except (TypeError, ValueError):
            return 10
        return 1 if limit <= 100 else 2 if limit <= 500 else 5 if limit <= 1000 else 10
    return 1


class RestRequestBudget:
    """单进程共享 token bucket 与短时熔断；不替代跨进程/跨主机配额协调。"""

    def __init__(self, *, requests_per_minute=1800, burst=60,
                 clock=time.monotonic, sleeper=time.sleep):
        if isinstance(requests_per_minute, bool) or not isinstance(requests_per_minute, (int, float)) or not math.isfinite(requests_per_minute) or requests_per_minute <= 0:
            raise ValueError("requests_per_minute 必须是有限正数")
        if isinstance(burst, bool) or not isinstance(burst, (int, float)) or not math.isfinite(burst) or burst <= 0:
            raise ValueError("burst 必须是有限正数")
        if not callable(clock) or not callable(sleeper):
            raise ValueError("clock 和 sleeper 必须可调用")
        self.rate = float(requests_per_minute) / 60.0
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.clock = clock
        self.sleeper = sleeper
        self._updated = clock()
        self._lock = threading.RLock()
        self._failures = deque()
        self._blocked_until = 0.0

    def acquire(self, weight=1):
        if isinstance(weight, bool) or not isinstance(weight, (int, float)) or not math.isfinite(weight) or weight <= 0 or weight > self.capacity:
            raise ValueError("请求权重必须是大于0且不超过 burst 的有限数字")
        while True:
            with self._lock:
                now = self.clock()
                if now < self._blocked_until:
                    raise RuntimeError("Binance 公共 REST 熔断中，暂时拒绝新请求")
                elapsed = max(0.0, now - self._updated)
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                self._updated = now
                if self.tokens >= weight:
                    self.tokens -= weight
                    return
                delay = (weight - self.tokens) / self.rate
            self.sleeper(delay)

    def record_response(self, status_code):
        """按 HTTP 状态更新熔断器；成功响应清理连续失败窗口。"""
        now = self.clock()
        with self._lock:
            if status_code is None or 200 <= status_code < 400:
                self._failures.clear()
                return
            if status_code == 418:
                self._blocked_until = max(self._blocked_until, now + 120.0)
                return
            if status_code == 429:
                self._failures.append((now, status_code))
                while self._failures and now - self._failures[0][0] > 30.0:
                    self._failures.popleft()
                if sum(code == 429 for _, code in self._failures) >= 3:
                    self._blocked_until = max(self._blocked_until, now + 30.0)
                return
            if isinstance(status_code, int) and 500 <= status_code <= 599:
                self._failures.append((now, status_code))
                while self._failures and now - self._failures[0][0] > 30.0:
                    self._failures.popleft()
                if sum(500 <= code <= 599 for _, code in self._failures) >= 5:
                    self._blocked_until = max(self._blocked_until, now + 15.0)
                return
            self._failures.clear()


DEFAULT_REQUEST_BUDGET = RestRequestBudget()


def request_json(url, *, timeout, opener, max_retries=MAX_RETRIES,
                 backoff_base_seconds=BACKOFF_BASE_SECONDS, weight=None,
                 budget=DEFAULT_REQUEST_BUDGET):
    """请求公开 JSON 接口；请求前扣权重，限流/网络错误有界重试。"""
    if isinstance(max_retries, bool) or not isinstance(max_retries, int) or not 0 <= max_retries <= 5:
        raise ValueError("max_retries 必须是 0 到 5 之间的整数")
    if isinstance(backoff_base_seconds, bool) or not isinstance(backoff_base_seconds, (int, float)):
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")
    try:
        base = float(backoff_base_seconds)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字") from error
    if not math.isfinite(base) or not 0 <= base <= MAX_RETRY_AFTER_SECONDS:
        raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")
    if budget is not None and not all(callable(getattr(budget, name, None)) for name in ("acquire", "record_response")):
        raise ValueError("budget 必须提供 acquire 和 record_response 方法，或为 None")
    request_weight = estimate_binance_request_weight(url) if weight is None else weight

    for attempt in range(max_retries + 1):
        if budget is not None:
            budget.acquire(request_weight)
        try:
            with opener(url, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
                if budget is not None:
                    budget.record_response(200)
                return payload
        except HTTPError as error:
            if budget is not None:
                budget.record_response(error.code)
            retryable = error.code == 429 or 500 <= error.code <= 599
            if not retryable or attempt >= max_retries:
                raise
            retry_after = error.headers.get("Retry-After") if error.headers else None
            if error.code == 429 and retry_after is not None:
                try:
                    delay = float(retry_after)
                except (TypeError, ValueError, OverflowError):
                    try:
                        retry_at = parsedate_to_datetime(retry_after)
                        delay = max(0.0, retry_at.timestamp() - time.time())
                    except (TypeError, ValueError, OverflowError):
                        raise error
                if not math.isfinite(delay) or delay < 0 or delay > MAX_RETRY_AFTER_SECONDS:
                    raise
            else:
                delay = base * (2 ** attempt)
            if delay:
                time.sleep(delay)
        except (URLError, TimeoutError, OSError):
            if attempt >= max_retries:
                raise
            delay = base * (2 ** attempt)
            if delay:
                time.sleep(delay)

    raise RuntimeError("公开行情请求重试状态异常")
