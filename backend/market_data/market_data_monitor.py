
"""行情数据质量监控模块。"""

import math
import threading

from .data_validator import validate_market_data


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

        self._lock = threading.Lock()

    def check(self, data):
        """
        检查行情数据。

        返回：
        True：行情有效且时间戳递增。
        False：无效、重复或时间戳倒退。
        """

        if not isinstance(data, dict):
            return False

        symbol = data.get("symbol")

        if not isinstance(symbol, str):
            return False

        symbol = symbol.strip().upper()

        if not symbol:
            return False

        if not validate_market_data(
            data,
            max_delay=self.max_delay,
        ):
            return False

        timestamp = float(data["timestamp"])
        price = float(data["price"])

        with self._lock:
            previous_timestamp = self.last_timestamps.get(symbol)

            if (
                previous_timestamp is not None
                and timestamp <= previous_timestamp
            ):
                return False

            self.last_timestamps[symbol] = timestamp
            self.last_prices[symbol] = price

        return True

    def reset(self, symbol=None):
        """清除指定币种或全部币种的历史记录。"""

        with self._lock:
            if symbol is None:
                self.last_timestamps.clear()
                self.last_prices.clear()
                return

            if not isinstance(symbol, str):
                raise ValueError("symbol 必须是字符串")

            symbol = symbol.strip().upper()

            if not symbol:
                raise ValueError("symbol 不能为空")

            self.last_timestamps.pop(symbol, None)
            self.last_prices.pop(symbol, None)
