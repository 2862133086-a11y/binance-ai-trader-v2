
"""行情数据质量监控模块。"""

import math
import threading
import time

from .data_validator import validate_market_data, validate_price


class MarketDataMonitor:
    """监控行情有效性、重复数据和时间戳倒退。"""

    def __init__(self, max_delay=30):
        if (
            isinstance(max_delay, bool)
            or not isinstance(max_delay, (int, float))
            or not math.isfinite(max_delay)
            or max_delay < 0
        ):
            raise ValueError("max_delay 必须是有限的非负数字")

        self.max_delay = max_delay

        self.last_timestamps = {}
        self.last_prices = {}
        self.last_sources = {}
        self.last_received_at_ms = {}
        self.last_timestamp_kinds = {}
        self._received_count = 0
        self._accepted_count = 0
        self._rejected_counts = {
            "invalid_format": 0,
            "invalid_price": 0,
            "invalid_timestamp": 0,
            "duplicate_or_old": 0,
            "other": 0,
        }

        self._lock = threading.Lock()

    def _reject(self, category):
        with self._lock:
            self._received_count += 1
            self._rejected_counts[category] += 1
        return False

    def check(self, data, update_price=True):
        """
        检查行情数据。

        update_price=True：
            检查通过后，同时更新价格和时间戳。

        update_price=False：
            检查通过后，只更新时间戳。

        返回：
            True：行情有效且时间戳递增。
            False：行情无效、重复或时间戳倒退。
        """

        if not isinstance(data, dict):
            return self._reject("invalid_format")

        symbol = data.get("symbol")

        if not isinstance(symbol, str):
            return self._reject("invalid_format")

        symbol = symbol.strip().upper()

        if not symbol or not isinstance(update_price, bool):
            return self._reject("invalid_format")

        if not validate_price(data.get("price")):
            return self._reject("invalid_price")
        if not validate_market_data(data, max_delay=self.max_delay):
            return self._reject("invalid_timestamp")

        try:
            timestamp = float(data["timestamp"])
            price = float(data["price"])
        except (TypeError, ValueError, OverflowError):
            return self._reject("other")

        # 统一使用毫秒时间戳存储，避免秒/毫秒混用导致
        # 同一行情源在单位切换时出现错误的时间倒退判断。
        timestamp_ms = (
            timestamp * 1000
            if timestamp <= 100000000000
            else timestamp
        )

        if not math.isfinite(timestamp_ms):
            return self._reject("invalid_timestamp")

        source = data.get("source")
        if not isinstance(source, str) or not source.strip():
            source = "unknown"
        source = source.strip()[:128]
        received_at_ms = data.get("received_at_ms")
        if (isinstance(received_at_ms, bool) or not isinstance(received_at_ms, int)
                or received_at_ms <= 0):
            received_at_ms = int(time.time() * 1000)
        timestamp_kind = data.get("timestamp_kind")
        if timestamp_kind not in {"exchange", "local_received"}:
            timestamp_kind = "unknown"

        with self._lock:
            self._received_count += 1
            previous_timestamp = self.last_timestamps.get(symbol)

            if (
                previous_timestamp is not None
                and timestamp_ms <= previous_timestamp
            ):
                self._rejected_counts["duplicate_or_old"] += 1
                return False

            self.last_timestamps[symbol] = timestamp_ms
            self.last_sources[symbol] = source
            self.last_received_at_ms[symbol] = received_at_ms
            self.last_timestamp_kinds[symbol] = timestamp_kind
            self._accepted_count += 1

            if update_price:
                self.last_prices[symbol] = price

        return True

    def record_price(self, symbol, price):
        """记录已经通过异常检测的正常价格。"""

        if not isinstance(symbol, str):
            return False

        symbol = symbol.strip().upper()

        if not symbol:
            return False

        if isinstance(price, bool) or not validate_price(price):
            return False

        try:
            price = float(price)
        except (TypeError, ValueError, OverflowError):
            return False

        with self._lock:
            self.last_prices[symbol] = price

        return True

    def reset(self, symbol=None):
        """清除指定币种或全部币种的历史记录。"""

        with self._lock:
            if symbol is None:
                self.last_timestamps.clear()
                self.last_prices.clear()
                self.last_sources.clear()
                self.last_received_at_ms.clear()
                self.last_timestamp_kinds.clear()
                return

            if not isinstance(symbol, str):
                raise ValueError("symbol 必须是字符串")

            symbol = symbol.strip().upper()

            if not symbol:
                raise ValueError("symbol 不能为空")

            self.last_timestamps.pop(symbol, None)
            self.last_prices.pop(symbol, None)
            self.last_sources.pop(symbol, None)
            self.last_received_at_ms.pop(symbol, None)
            self.last_timestamp_kinds.pop(symbol, None)

    def snapshot(self, now_ms=None):
        """返回可供API/仪表盘使用的行情质量快照与陈旧告警。"""
        if now_ms is None:
            now_ms = int(time.time() * 1000)
        if (
            isinstance(now_ms, bool)
            or not isinstance(now_ms, int)
            or now_ms < 0
        ):
            raise ValueError("now_ms必须是非负毫秒整数")

        with self._lock:
            symbols = {}
            alerts = []
            stale_after_ms = self.max_delay * 1000
            for symbol, timestamp in self.last_timestamps.items():
                age_ms = max(0.0, now_ms - timestamp)
                stale = age_ms > stale_after_ms
                symbols[symbol] = {
                    "last_timestamp_ms": timestamp,
                    "received_at_ms": self.last_received_at_ms.get(symbol),
                    "source": self.last_sources.get(symbol, "unknown"),
                    "timestamp_kind": self.last_timestamp_kinds.get(symbol, "unknown"),
                    "age_ms": round(age_ms, 3),
                    "last_price": self.last_prices.get(symbol),
                    "status": "stale" if stale else "healthy",
                }
                if stale:
                    alerts.append({
                        "type": "stale_market_data",
                        "symbol": symbol,
                        "age_ms": round(age_ms, 3),
                    })

            if not symbols:
                status = "unknown"
            elif alerts:
                status = "degraded"
            else:
                status = "healthy"

            return {
                "status": status,
                "max_delay_seconds": self.max_delay,
                "received_count": self._received_count,
                "accepted_count": self._accepted_count,
                "rejected_count": sum(self._rejected_counts.values()),
                "rejected_by_reason": dict(self._rejected_counts),
                "symbols": symbols,
                "alerts": alerts,
            }



    def dispatch_alerts(self, dispatcher, now_ms=None):
        """显式分发当前快照中的陈旧行情告警；不会在只读snapshot/API查询时发送。"""
        dispatch = getattr(dispatcher, "dispatch", None)
        if not callable(dispatch):
            raise ValueError("dispatcher必须提供dispatch方法")
        snapshot = self.snapshot(now_ms=now_ms)
        results = []
        for alert in snapshot["alerts"]:
            symbol = alert["symbol"]
            results.append(dispatch({
                "category": alert["type"],
                "severity": "warning",
                "symbol": symbol,
                "message": f"{symbol}行情数据已陈旧",
                "details": {
                    "age_ms": alert["age_ms"],
                    "max_delay_seconds": snapshot["max_delay_seconds"],
                },
            }))
        return results

    def reset_metrics(self):
        """重置计数器，不清除行情时间戳和最新价格。"""
        with self._lock:
            self._received_count = 0
            self._accepted_count = 0
            for key in self._rejected_counts:
                self._rejected_counts[key] = 0
