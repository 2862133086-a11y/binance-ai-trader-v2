"""统一记录行情传输延迟与AI请求耗时；仅用于观测，不参与交易授权。"""
from __future__ import annotations

from collections import defaultdict, deque
import math
import threading
import time


class LatencyMetrics:
    """进程内有界延迟样本。行情延迟使用事件时间与接收墙钟时间差；
    AI耗时使用单调时钟测量，避免系统时钟调整影响请求耗时。
    """

    def __init__(self, *, max_samples: int = 2000):
        if isinstance(max_samples, bool) or not isinstance(max_samples, int) or not 10 <= max_samples <= 100000:
            raise ValueError("max_samples必须在10到100000之间")
        self.max_samples = max_samples
        self._data = defaultdict(lambda: deque(maxlen=max_samples))
        self._ai = defaultdict(lambda: deque(maxlen=max_samples))
        self._clock_skew = defaultdict(int)
        self._lock = threading.Lock()

    @staticmethod
    def _valid_number(value, name):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{name}必须是有限数字")

    def record_market_data(self, symbol: str, event_time_ms: int, *, received_time_ms: int | None = None):
        if not isinstance(symbol, str) or not symbol.strip() or len(symbol) > 64:
            raise ValueError("symbol无效")
        self._valid_number(event_time_ms, "event_time_ms")
        received = time.time_ns() / 1_000_000 if received_time_ms is None else received_time_ms
        self._valid_number(received, "received_time_ms")
        delay = float(received) - float(event_time_ms)
        key = symbol.strip().upper()
        with self._lock:
            if delay < 0:
                # Negative delay indicates clock skew or invalid event time.
                # Exclude it from latency percentiles.
                self._clock_skew[key] += 1
            else:
                self._data[key].append(delay)
        return {
            "symbol": key,
            "event_to_receive_ms": round(delay, 3) if delay >= 0 else None,
            "clock_skew": delay < 0,
        }

    def record_ai_request(self, provider: str, duration_ms: float, *, model: str = "unknown", status: str = "success"):
        if not isinstance(provider, str) or not provider.strip() or len(provider) > 32:
            raise ValueError("provider无效")
        if not isinstance(model, str) or not model.strip() or len(model) > 128:
            raise ValueError("model无效")
        if not isinstance(status, str) or status not in {"success", "error", "timeout", "fallback"}:
            raise ValueError("status无效")
        self._valid_number(duration_ms, "duration_ms")
        if duration_ms < 0:
            raise ValueError("duration_ms不能为负数")
        key = f"{provider.strip().lower()}:{model.strip()}"
        with self._lock:
            self._ai[key].append({"duration_ms": float(duration_ms), "status": status})
        return {"provider": provider.strip().lower(), "model": model, "duration_ms": round(float(duration_ms), 3), "status": status}

    @staticmethod
    def _summary(values):
        ordered = sorted(values)
        if not ordered:
            return {"count": 0, "p50_ms": None, "p95_ms": None, "p99_ms": None, "max_ms": None}
        def percentile(p):
            index = max(0, math.ceil(p * len(ordered)) - 1)
            return round(ordered[index], 3)
        return {
            "count": len(ordered),
            "p50_ms": percentile(0.50),
            "p95_ms": percentile(0.95),
            "p99_ms": percentile(0.99),
            "max_ms": round(ordered[-1], 3),
        }

    def snapshot(self):
        with self._lock:
            market = {
                symbol: {
                    **self._summary(list(values)),
                    "clock_skew_count": self._clock_skew[symbol],
                }
                for symbol, values in self._data.items()
            }
            ai = {}
            for key, records in self._ai.items():
                durations = [item["duration_ms"] for item in records]
                statuses = {}
                for item in records:
                    statuses[item["status"]] = statuses.get(item["status"], 0) + 1
                ai[key] = {**self._summary(durations), "statuses": statuses}
        return {
            "market_data_event_to_receive": market,
            "ai_request_latency": ai,
            "trading_authorized": False,
        }
