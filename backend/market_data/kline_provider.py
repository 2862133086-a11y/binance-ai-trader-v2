
"""币安 USDT 永续合约历史 K 线获取模块。"""

import json
import math
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .data_validator import validate_kline
from .market_data_cache import MarketDataCache


BASE_URL = "https://fapi.binance.com/fapi/v1/klines"

SUPPORTED_INTERVALS = {
    "1m",
    "3m",
    "5m",
    "15m",
    "30m",
    "1h",
    "2h",
    "4h",
    "6h",
    "8h",
    "12h",
    "1d",
    "3d",
    "1w",
    "1M",
}


class BinanceKlineProvider:
    """获取币安永续合约历史 K 线并写入统一缓存。"""

    def __init__(self, cache=None, timeout=10):
        if cache is not None and not isinstance(
            cache,
            MarketDataCache,
        ):
            raise ValueError("cache 必须是 MarketDataCache 实例")

        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout 必须是有限正数")

        self.cache = (
            cache
            if cache is not None
            else MarketDataCache()
        )

        self.timeout = timeout

    @staticmethod
    def _validate_symbol(symbol):
        """检查交易对名称。"""

        if not isinstance(symbol, str):
            raise ValueError("symbol 必须是字符串")

        symbol = symbol.strip().upper()

        if (
            not symbol
            or not symbol.isalnum()
            or len(symbol) > 30
        ):
            raise ValueError("交易对名称无效")

        return symbol

    @staticmethod
    def _validate_interval(interval):
        """检查 K 线周期。"""

        if (
            not isinstance(interval, str)
            or interval not in SUPPORTED_INTERVALS
        ):
            raise ValueError("不支持的 K 线周期")

        return interval

    @staticmethod
    def _validate_limit(limit):
        """检查请求数量。"""

        if (
            isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 1500
        ):
            raise ValueError(
                "limit 必须是 1 到 1500 之间的整数"
            )

        return limit

    @staticmethod
    def _parse_kline(raw):
        """将币安原始 K 线转换为统一格式。"""

        if not isinstance(raw, list) or len(raw) < 7:
            return None

        try:
            kline = {
                "open_time": int(raw[0]),
                "open": float(raw[1]),
                "high": float(raw[2]),
                "low": float(raw[3]),
                "close": float(raw[4]),
                "volume": float(raw[5]),
                "close_time": int(raw[6]),
            }

        except (TypeError, ValueError, OverflowError):
            return None

        if not validate_kline(kline):
            return None

        if kline["open_time"] < 0:
            return None

        if kline["close_time"] < kline["open_time"]:
            return None

        return kline

    def fetch_klines(
        self,
        symbol,
        interval="5m",
        limit=500,
    ):
        """从币安获取已经收盘的历史 K 线。"""

        symbol = self._validate_symbol(symbol)
        interval = self._validate_interval(interval)
        limit = self._validate_limit(limit)

        params = urlencode({
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        })

        request = Request(
            f"{BASE_URL}?{params}",
            headers={
                "User-Agent": "Binance-AI-Trader/1.0",
            },
        )

        try:
            with urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                payload = json.loads(
                    response.read().decode("utf-8")
                )

        except (
            URLError,
            TimeoutError,
            OSError,
            ValueError,
        ) as error:
            return {
                "status": "error",
                "message": f"获取 K 线失败：{error}",
                "data": [],
            }

        if not isinstance(payload, list):
            return {
                "status": "error",
                "message": "币安返回的数据格式无效",
                "data": [],
            }

        now_ms = int(time.time() * 1000)

        parsed = []

        for raw in payload:
            kline = self._parse_kline(raw)

            if kline is None:
                continue

            # 未收盘的 K 线不能进入策略缓存
            if kline["close_time"] >= now_ms:
                continue

            parsed.append(kline)

        # 按开盘时间去重，重复数据以最后一条为准
        unique = {}

        for kline in parsed:
            unique[kline["open_time"]] = kline

        result = [
            unique[timestamp]
            for timestamp in sorted(unique)
        ]

        return {
            "status": "success",
            "message": "获取 K 线成功",
            "symbol": symbol,
            "interval": interval,
            "count": len(result),
            "data": result,
        }

    def fetch_and_cache(
        self,
        symbol,
        interval="5m",
        limit=500,
    ):
        """获取历史 K 线并原子性写入统一缓存。"""

        result = self.fetch_klines(
            symbol=symbol,
            interval=interval,
            limit=limit,
        )

        if result["status"] != "success":
            return result

        try:
            cached_klines = []

            for kline in result["data"]:
                cached_kline = dict(kline)
                cached_kline["interval"] = result["interval"]
                cached_klines.append(cached_kline)

            # 整批校验并提交，避免逐根写入产生部分更新
            self.cache.add_klines(
                result["symbol"],
                cached_klines,
            )

        except (ValueError, TypeError) as error:
            return {
                "status": "error",
                "message": f"写入行情缓存失败：{error}",
                "data": [],
            }

        return {
            "status": "success",
            "message": "历史 K 线已写入缓存",
            "symbol": result["symbol"],
            "interval": result["interval"],
            "count": result["count"],
            "data": result["data"],
        }


if __name__ == "__main__":
    provider = BinanceKlineProvider()

    result = provider.fetch_and_cache(
        symbol="BTCUSDT",
        interval="5m",
        limit=100,
    )

    print(result["message"])
    print("获取数量：", result.get("count", 0))
