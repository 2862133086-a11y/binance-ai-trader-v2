
"""行情数据质量监控模块。"""

import math
import threading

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

        self._lock = threading.Lock()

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
            return False

        symbol = data.get("symbol")

        if not isinstance(symbol, str):
            return False

        symbol = symbol.strip().upper()

        if not symbol:
            return False

        if not isinstance(update_price, bool):
            return False

        if not validate_market_data(
            data,
            max_delay=self.max_delay,
        ):
            return False

        try:
            timestamp = float(data["timestamp"])
            price = float(data["price"])
        except (TypeError, ValueError, OverflowError):
            return False

        # 统一使用毫秒时间戳存储，避免秒/毫秒混用导致
        # 同一行情源在单位切换时出现错误的时间倒退判断。
        timestamp_ms = (
            timestamp * 1000
            if timestamp <= 100000000000
            else timestamp
        )

        if not math.isfinite(timestamp_ms):
            return False

        with self._lock:
            previous_timestamp = self.last_timestamps.get(symbol)

            if (
                previous_timestamp is not None
                and timestamp_ms <= previous_timestamp
            ):
                return False

            self.last_timestamps[symbol] = timestamp_ms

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
                return

            if not isinstance(symbol, str):
                raise ValueError("symbol 必须是字符串")

            symbol = symbol.strip().upper()

            if not symbol:
                raise ValueError("symbol 不能为空")

            self.last_timestamps.pop(symbol, None)
            self.last_prices.pop(symbol, None)
