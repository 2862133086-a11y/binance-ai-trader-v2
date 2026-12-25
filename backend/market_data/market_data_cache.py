
"""统一行情缓存模块。"""

import math
import threading
from collections import OrderedDict

from .data_validator import validate_kline


class MarketDataCache:
    """统一管理最新价格和按周期隔离的历史 K 线数据。"""

    def __init__(self, max_klines=500):
        if (
            isinstance(max_klines, bool)
            or not isinstance(max_klines, int)
            or max_klines <= 0
        ):
            raise ValueError("max_klines 必须是正整数")

        self.max_klines = max_klines
        self.latest_prices = {}

        # 结构：交易对 -> 周期 -> 有序 K 线字典
        self.klines = {}

        self._lock = threading.RLock()
        self._sequence = 0

    def update_price(self, symbol, price):
        """更新指定币种的最新价格。"""

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")

        if isinstance(price, bool):
            raise ValueError("price 不能是布尔值")

        try:
            price = float(price)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("price 必须是有效数字")

        if not math.isfinite(price) or price <= 0:
            raise ValueError("price 必须是有限正数")

        symbol = symbol.strip().upper()

        with self._lock:
            self.latest_prices[symbol] = price

    def invalidate_price(self, symbol):
        """使指定交易对的最新价格失效，但保留历史 K 线。"""
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")
        symbol = symbol.strip().upper()
        with self._lock:
            self.latest_prices.pop(symbol, None)

    def get_latest_price(self, symbol):
        """获取指定币种的最新价格。"""

        if not isinstance(symbol, str):
            return None

        symbol = symbol.strip().upper()

        with self._lock:
            return self.latest_prices.get(symbol)

    @staticmethod
    def _prepare_kline(kline):
        """校验并复制单根 K 线。"""

        if not isinstance(kline, dict):
            raise ValueError("kline 必须是字典")

        if not validate_kline(kline):
            raise ValueError("K 线数据无效")

        item = dict(kline)

        interval = item.get("interval", "default")

        if not isinstance(interval, str) or not interval.strip():
            raise ValueError("K 线周期必须是非空字符串")

        item["interval"] = interval.strip()

        open_time = item.get("open_time")

        if open_time is not None:
            if (
                isinstance(open_time, bool)
                or not isinstance(open_time, int)
                or open_time < 0
            ):
                raise ValueError("open_time 必须是非负整数")

        close_time = item.get("close_time")

        if close_time is not None:
            if (
                isinstance(close_time, bool)
                or not isinstance(close_time, int)
                or close_time < 0
            ):
                raise ValueError("close_time 必须是非负整数")

            if open_time is not None and close_time < open_time:
                raise ValueError("close_time 不能早于 open_time")

        return item

    def add_kline(self, symbol, kline):
        """添加单根 K 线，相同周期和开盘时间的数据自动覆盖。"""

        self.add_klines(symbol, [kline])

    def add_klines(self, symbol, klines):
        """
        批量添加 K 线。

        所有数据先完成校验，再统一提交。
        同一批次发生校验错误时，不会写入任何数据。
        每个交易对、每个周期分别限制缓存容量。
        """

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("symbol 必须是非空字符串")

        if not isinstance(klines, (list, tuple)):
            raise ValueError("klines 必须是列表或元组")

        symbol = symbol.strip().upper()

        # 先在锁外完成全部数据校验
        prepared = [
            self._prepare_kline(kline)
            for kline in klines
        ]

        with self._lock:
            # 暂存更新，避免部分提交
            current = self.klines.get(symbol, {})

            staged = {
                interval: OrderedDict(history)
                for interval, history in current.items()
            }

            next_sequence = self._sequence

            for item in prepared:
                interval = item["interval"]

                if interval not in staged:
                    staged[interval] = OrderedDict()

                history = staged[interval]
                open_time = item.get("open_time")

                if open_time is None:
                    next_sequence += 1
                    key = ("sequence", next_sequence)
                else:
                    key = ("open_time", open_time)

                # 相同周期、相同开盘时间直接覆盖
                history[key] = item

            # WebSocket 重连/补数可能乱序到达。必须按交易所开盘时间排序后
            # 再淘汰最旧数据，不能按到达顺序淘汰，否则迟到的旧 K 线会挤掉新数据。
            for interval, history in staged.items():
                ordered = sorted(
                    history.items(),
                    key=lambda pair: (
                        0 if pair[0][0] == "open_time" else 1,
                        pair[0][1],
                    ),
                )
                staged[interval] = OrderedDict(ordered)

                # 只限制当前周期的缓存数量
                while len(staged[interval]) > self.max_klines:
                    staged[interval].popitem(last=False)

            # 所有操作完成后统一提交
            if prepared:
                self.klines[symbol] = staged
                self._sequence = next_sequence

    def get_klines(self, symbol, limit=None, interval=None):
        """获取指定交易对的历史 K 线，可按周期筛选。"""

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
            symbol_history = self.klines.get(symbol)

            if symbol_history is None:
                return []

            result = []

            if interval is not None:
                histories = [
                    symbol_history.get(interval, OrderedDict())
                ]
            else:
                histories = list(symbol_history.values())

            for history in histories:
                result.extend(
                    dict(item)
                    for item in history.values()
                )

            # 按开盘时间排序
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
