
"""统一行情缓存模块。"""

import math
import threading
from collections import deque

from .data_validator import validate_kline


class MarketDataCache:
    """统一管理最新价格和历史 K 线数据。"""

    def __init__(self, max_klines=500):
        if (
            isinstance(max_klines, bool)
            or not isinstance(max_klines, int)
            or max_klines <= 0
        ):
            raise ValueError("max_klines 必须是正整数")

        self.max_klines = max_klines

        self.latest_prices = {}
        self.klines = {}

        self._lock = threading.RLock()

    def update_price(self, symbol, price):
        """更新指定币种的最新价格。"""

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")

        try:
            price = float(price)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("price 必须是有效数字")

        if not math.isfinite(price) or price <= 0:
            raise ValueError("price 必须是有限正数")

        symbol = symbol.strip().upper()

        with self._lock:
            self.latest_prices[symbol] = price

    def get_latest_price(self, symbol):
        """获取指定币种的最新价格。"""

        if not isinstance(symbol, str):
            return None

        symbol = symbol.strip().upper()

        with self._lock:
            return self.latest_prices.get(symbol)

    def add_kline(self, symbol, kline):
        """添加经过校验的 K 线，并限制历史数据长度。"""

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")

        if not isinstance(kline, dict):
            raise ValueError("kline 必须是字典")

        if not validate_kline(kline):
            raise ValueError("K 线数据无效")

        symbol = symbol.strip().upper()

        with self._lock:
            if symbol not in self.klines:
                self.klines[symbol] = deque(
                    maxlen=self.max_klines
                )

            self.klines[symbol].append(dict(kline))

    def get_klines(self, symbol, limit=None):
        """获取指定币种的历史 K 线。"""

        if not isinstance(symbol, str):
            return []

        if limit is not None:
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit <= 0
            ):
                raise ValueError("limit 必须是正整数")

        symbol = symbol.strip().upper()

        with self._lock:
            history = self.klines.get(symbol)

            if history is None:
                return []

            result = list(history)

            if limit is not None:
                result = result[-limit:]

            return [dict(item) for item in result]

    def clear(self, symbol=None):
        """清除指定币种或全部行情缓存。"""

        with self._lock:
            if symbol is None:
                self.latest_prices.clear()
                self.klines.clear()
                return

            if not isinstance(symbol, str):
                raise ValueError("symbol 必须是字符串")

            symbol = symbol.strip().upper()

            self.latest_prices.pop(symbol, None)
            self.klines.pop(symbol, None)
