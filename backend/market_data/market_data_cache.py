
"""统一行情缓存模块。"""

import math
import threading
from collections import OrderedDict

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

        # 每个交易对分别保存不同周期的 K 线
        self.klines = {}

        self._lock = threading.RLock()
        self._sequence = 0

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
        """添加 K 线，相同周期和开盘时间的数据自动更新。"""

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")

        if not isinstance(kline, dict):
            raise ValueError("kline 必须是字典")

        if not validate_kline(kline):
            raise ValueError("K 线数据无效")

        symbol = symbol.strip().upper()
        item = dict(kline)

        interval = item.get("interval", "default")

        if not isinstance(interval, str) or not interval.strip():
            raise ValueError("K 线周期必须是非空字符串")

        interval = interval.strip()

        open_time = item.get("open_time")

        if open_time is not None:
            if (
                isinstance(open_time, bool)
                or not isinstance(open_time, int)
                or open_time < 0
            ):
                raise ValueError("open_time 必须是非负整数")

            key = (interval, open_time)

        else:
            # 兼容没有开盘时间的旧测试数据
            with self._lock:
                self._sequence += 1
                key = (interval, "sequence", self._sequence)

        with self._lock:
            if symbol not in self.klines:
                self.klines[symbol] = OrderedDict()

            history = self.klines[symbol]

            # 同一根 K 线直接覆盖，不重复追加
            history[key] = item

            # 超出容量时，删除最早写入的记录
            while len(history) > self.max_klines:
                history.popitem(last=False)

    def get_klines(self, symbol, limit=None, interval=None):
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

        if interval is not None:
            if (
                not isinstance(interval, str)
                or not interval.strip()
            ):
                raise ValueError("interval 必须是非空字符串")

            interval = interval.strip()

        symbol = symbol.strip().upper()

        with self._lock:
            history = self.klines.get(symbol)

            if history is None:
                return []

            result = []

            for item in history.values():
                if (
                    interval is not None
                    and item.get("interval", "default") != interval
                ):
                    continue

                result.append(dict(item))

            # 有开盘时间的 K 线按时间排序
            result.sort(
                key=lambda item: (
                    item.get("open_time") is None,
                    item.get("open_time")
                    if item.get("open_time") is not None
                    else 0,
                )
            )

            if limit is not None:
                result = result[-limit:]

            return result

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
