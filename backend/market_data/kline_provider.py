
"""币安 USDT 永续合约历史 K 线获取模块。"""

import json
import math
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .data_validator import validate_kline
from .kline_integrity_checker import KlineIntegrityChecker
from .market_data_cache import MarketDataCache
from .http_client import request_json


BASE_URL = "https://fapi.binance.com/fapi/v1/klines"
SPOT_BASE_URL = "https://api.binance.com/api/v3/klines"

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

    def __init__(
        self, cache=None, timeout=10, *, max_retries=2,
        backoff_base_seconds=0.25, _base_url=None,
    ):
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

        if (
            isinstance(max_retries, bool)
            or not isinstance(max_retries, int)
            or not 0 <= max_retries <= 5
        ):
            raise ValueError("max_retries 必须是 0 到 5 之间的整数")
        if isinstance(backoff_base_seconds, bool) or not isinstance(
            backoff_base_seconds, (int, float)
        ):
            raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")
        try:
            backoff_base_seconds = float(backoff_base_seconds)
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(
                "backoff_base_seconds 必须是 0 到 5 秒之间的有限数字"
            ) from error
        if not math.isfinite(backoff_base_seconds) or not 0 <= backoff_base_seconds <= 5:
            raise ValueError("backoff_base_seconds 必须是 0 到 5 秒之间的有限数字")

        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff_base_seconds = backoff_base_seconds
        if _base_url not in (None, BASE_URL, SPOT_BASE_URL):
            raise ValueError("K线provider只允许币安公开现货或USDT永续端点")
        self._base_url = _base_url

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

        # bool是int的子类，必须在数值转换前拒绝，避免True被当作1.0价格。
        if any(
            index < len(raw) and isinstance(raw[index], bool)
            for index in (0, 1, 2, 3, 4, 5, 6, 7, 9, 10)
        ):
            return None

        try:
            kline = {
                "open_time": int(raw[0]),
                "open": float(raw[1]),
                "high": float(raw[2]),
                "low": float(raw[3]),
                "close": float(raw[4]),
                "volume": float(raw[5]),
                "quote_volume": float(raw[7]) if len(raw) > 7 and raw[7] is not None else None,
                "close_time": int(raw[6]),
                "taker_buy_base_volume": (
                    float(raw[9]) if len(raw) > 9 and raw[9] is not None else None
                ),
                "taker_buy_quote_volume": (
                    float(raw[10]) if len(raw) > 10 and raw[10] is not None else None
                ),
            }

        except (TypeError, ValueError, OverflowError):
            return None

        if not validate_kline(kline):
            return None

        quote_volume = kline["quote_volume"]
        if quote_volume is not None and (
            not math.isfinite(quote_volume) or quote_volume < 0
        ):
            return None

        taker_buy_volume = kline["taker_buy_base_volume"]
        if taker_buy_volume is not None and (
            not math.isfinite(taker_buy_volume)
            or taker_buy_volume < 0
            or taker_buy_volume > kline["volume"]
        ):
            return None

        taker_buy_quote_volume = kline["taker_buy_quote_volume"]
        if taker_buy_quote_volume is not None and (
            not math.isfinite(taker_buy_quote_volume)
            or taker_buy_quote_volume < 0
            or (
                quote_volume is not None
                and taker_buy_quote_volume > quote_volume
            )
        ):
            return None

        if kline["open_time"] < 0:
            return None

        if kline["close_time"] < kline["open_time"]:
            return None

        return kline

    @staticmethod
    def _validate_raw_kline_time(kline, interval, current_time):
        """即使K线尚未收盘，也必须校验其周期边界和时间真实性。"""
        open_time = kline["open_time"]
        close_time = kline["close_time"]

        if open_time > current_time:
            raise ValueError("K线开盘时间位于未来")

        if interval == "1M":
            try:
                open_date = datetime.fromtimestamp(
                    open_time / 1000,
                    tz=timezone.utc,
                )
            except (ValueError, OverflowError, OSError):
                raise ValueError("月线开盘时间无效") from None

            if (
                open_date.day != 1
                or open_date.hour != 0
                or open_date.minute != 0
                or open_date.second != 0
                or open_date.microsecond != 0
            ):
                raise ValueError("月线开盘时间没有对齐UTC自然月")

            if open_date.month == 12:
                next_month = datetime(
                    open_date.year + 1,
                    1,
                    1,
                    tzinfo=timezone.utc,
                )
            else:
                next_month = datetime(
                    open_date.year,
                    open_date.month + 1,
                    1,
                    tzinfo=timezone.utc,
                )

            expected_close_time = (
                int(next_month.timestamp() * 1000) - 1
            )
        else:
            checker = KlineIntegrityChecker(interval)
            offset = 4 * 86_400_000 if interval == "1w" else 0

            if (open_time - offset) % checker.interval_ms != 0:
                raise ValueError("K线开盘时间没有对齐UTC周期边界")

            expected_close_time = (
                open_time + checker.interval_ms - 1
            )

        if close_time != expected_close_time:
            raise ValueError("K线时间跨度与请求周期不匹配")

    @staticmethod
    def _validate_raw_kline_sequence(klines, interval):
        """检查原始响应（包括未收盘K线）的顺序、重复和缺失周期。"""
        if len(klines) < 2:
            return

        timestamps = [item["open_time"] for item in klines]

        for index in range(1, len(timestamps)):
            previous_time = timestamps[index - 1]
            current_time_value = timestamps[index]

            if current_time_value <= previous_time:
                raise ValueError("原始K线存在重复时间戳或时间顺序倒退")

            if interval == "1M":
                previous_date = datetime.fromtimestamp(
                    previous_time / 1000,
                    tz=timezone.utc,
                )
                current_date = datetime.fromtimestamp(
                    current_time_value / 1000,
                    tz=timezone.utc,
                )
                month_difference = (
                    (current_date.year - previous_date.year) * 12
                    + current_date.month
                    - previous_date.month
                )
                if month_difference != 1:
                    raise ValueError("原始月线存在缺失周期")
            else:
                checker = KlineIntegrityChecker(interval)
                if (
                    current_time_value - previous_time
                    != checker.interval_ms
                ):
                    raise ValueError("原始K线存在缺失或异常周期")

    @staticmethod
    def _check_monthly_klines(klines, current_time):
        """按照 UTC 自然月检查月线完整性。"""

        errors = []
        valid_items = []

        for index, kline in enumerate(klines):
            open_time = kline["open_time"]
            close_time = kline["close_time"]

            try:
                open_date = datetime.fromtimestamp(
                    open_time / 1000,
                    tz=timezone.utc,
                )
            except (ValueError, OverflowError, OSError):
                errors.append(
                    f"第{index}根月线的开盘时间无效"
                )
                continue

            if (
                open_date.day != 1
                or open_date.hour != 0
                or open_date.minute != 0
                or open_date.second != 0
                or open_date.microsecond != 0
            ):
                errors.append(
                    f"第{index}根月线没有对齐UTC自然月边界"
                )
                continue

            if open_date.month == 12:
                next_month = datetime(
                    open_date.year + 1,
                    1,
                    1,
                    tzinfo=timezone.utc,
                )
            else:
                next_month = datetime(
                    open_date.year,
                    open_date.month + 1,
                    1,
                    tzinfo=timezone.utc,
                )

            expected_close_time = (
                int(next_month.timestamp() * 1000) - 1
            )

            if close_time != expected_close_time:
                errors.append(
                    f"第{index}根月线的时间跨度与自然月不匹配"
                )
                continue

            if open_time > current_time:
                errors.append(
                    f"第{index}根月线的开盘时间位于未来"
                )
                continue

            if close_time > current_time:
                errors.append(
                    f"第{index}根月线尚未收盘"
                )
                continue

            valid_items.append((index, open_time))

        timestamps = [
            timestamp
            for _, timestamp in valid_items
        ]

        if len(timestamps) != len(set(timestamps)):
            errors.append("发现重复月线开盘时间")

        for position in range(1, len(valid_items)):
            _, previous_time = valid_items[position - 1]
            current_index, current_time_value = valid_items[position]

            if current_time_value < previous_time:
                errors.append(
                    f"第{current_index}根月线时间戳倒退"
                )

        unique_timestamps = sorted(set(timestamps))

        missing_timestamps = []

        for position in range(1, len(unique_timestamps)):
            previous_time = unique_timestamps[position - 1]
            current_time_value = unique_timestamps[position]

            previous_date = datetime.fromtimestamp(
                previous_time / 1000,
                tz=timezone.utc,
            )

            current_date = datetime.fromtimestamp(
                current_time_value / 1000,
                tz=timezone.utc,
            )

            month_difference = (
                (current_date.year - previous_date.year) * 12
                + current_date.month
                - previous_date.month
            )

            if month_difference > 1:
                year = previous_date.year
                month = previous_date.month

                for _ in range(month_difference - 1):
                    month += 1

                    if month > 12:
                        month = 1
                        year += 1

                    missing_date = datetime(
                        year,
                        month,
                        1,
                        tzinfo=timezone.utc,
                    )

                    missing_timestamps.append(
                        int(missing_date.timestamp() * 1000)
                    )

        if missing_timestamps:
            errors.append(
                f"发现{len(missing_timestamps)}个缺失月线周期"
            )

        return errors

    @staticmethod
    def _validate_integrity(klines, interval, current_time):
        """检查整批 K 线数据的完整性。"""

        if interval == "1M":
            errors = BinanceKlineProvider._check_monthly_klines(
                klines,
                current_time,
            )

            return {
                "valid": len(errors) == 0,
                "errors": errors,
            }

        checker = KlineIntegrityChecker(interval)

        return checker.check(
            klines,
            current_time=current_time,
        )

    def fetch_klines(
        self,
        symbol,
        interval="5m",
        limit=500,
        start_time_ms=None,
        end_time_ms=None,
    ):
        """从币安获取并检查已经收盘的历史 K 线。"""

        symbol = self._validate_symbol(symbol)
        interval = self._validate_interval(interval)
        limit = self._validate_limit(limit)
        for field, value in (
            ("start_time_ms", start_time_ms),
            ("end_time_ms", end_time_ms),
        ):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 0
            ):
                raise ValueError(f"{field}必须是非负毫秒整数")
        if (
            start_time_ms is not None
            and end_time_ms is not None
            and start_time_ms > end_time_ms
        ):
            raise ValueError("start_time_ms不能晚于end_time_ms")

        request_params = {
            "symbol": symbol,
            "interval": interval,
            "limit": limit,
        }
        if start_time_ms is not None:
            request_params["startTime"] = start_time_ms
        if end_time_ms is not None:
            request_params["endTime"] = end_time_ms
        params = urlencode(request_params)

        request = Request(
            f"{self._base_url or BASE_URL}?{params}",
            headers={
                "User-Agent": "Binance-AI-Trader/1.0",
            },
        )

        try:
            payload = request_json(
                request,
                timeout=self.timeout,
                opener=urlopen,
                max_retries=self.max_retries,
                backoff_base_seconds=self.backoff_base_seconds,
            )
        except HTTPError as error:
            return {
                "status": "error",
                "message": f"获取 K 线失败：HTTP {error.code}",
                "data": [],
            }
        except (URLError, TimeoutError, OSError, ValueError) as error:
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
        raw_klines = []

        for index, raw in enumerate(payload):
            kline = self._parse_kline(raw)

            if kline is None:
                return {
                    "status": "error",
                    "message": (
                        f"第{index}条币安 K 线数据格式或数值无效"
                    ),
                    "data": [],
                }

            try:
                self._validate_raw_kline_time(
                    kline,
                    interval,
                    now_ms,
                )
            except ValueError as error:
                return {
                    "status": "error",
                    "message": (
                        f"第{index}条币安 K 线时间无效：{error}"
                    ),
                    "data": [],
                }

            raw_klines.append(kline)

            # 未收盘的 K 线不进入指标计算，但必须先通过结构校验
            if kline["close_time"] >= now_ms:
                continue

            parsed.append(kline)

        try:
            self._validate_raw_kline_sequence(
                raw_klines,
                interval,
            )
        except (ValueError, TypeError, OverflowError) as error:
            return {
                "status": "error",
                "message": f"原始K线序列检查失败：{error}",
                "data": [],
            }

        # 再检查已收盘K线的连续性和完整性
        # 不提前排序，也不自动去重，避免掩盖异常
        try:
            integrity = self._validate_integrity(
                parsed,
                interval,
                now_ms,
            )
        except (ValueError, TypeError) as error:
            return {
                "status": "error",
                "message": f"K 线完整性检查失败：{error}",
                "data": [],
            }

        if not integrity["valid"]:
            return {
                "status": "error",
                "message": (
                    "K 线完整性检查失败："
                    + "；".join(integrity["errors"])
                ),
                "data": [],
            }

        return {
            "status": "success",
            "message": "获取并检查 K 线成功",
            "symbol": symbol,
            "interval": interval,
            "count": len(parsed),
            "data": parsed,
        }


    @staticmethod
    def _next_kline_open_time(last_open_time, interval):
        """计算下一根K线开盘时间，正确处理自然月周期。"""
        if interval == "1M":
            current = datetime.fromtimestamp(
                last_open_time / 1000,
                tz=timezone.utc,
            )
            if current.month == 12:
                next_open = datetime(
                    current.year + 1, 1, 1, tzinfo=timezone.utc,
                )
            else:
                next_open = datetime(
                    current.year, current.month + 1, 1,
                    tzinfo=timezone.utc,
                )
            return int(next_open.timestamp() * 1000)
        return last_open_time + KlineIntegrityChecker(interval).interval_ms

    def fetch_klines_range(
        self,
        symbol,
        interval,
        start_time_ms,
        end_time_ms,
        *,
        limit=1000,
        max_pages=20,
    ):
        """有界分页获取历史K线；任一页或跨页连续性异常时整批失败。"""
        symbol = self._validate_symbol(symbol)
        interval = self._validate_interval(interval)
        limit = self._validate_limit(limit)
        if (
            isinstance(start_time_ms, bool)
            or not isinstance(start_time_ms, int)
            or start_time_ms < 0
        ):
            raise ValueError("start_time_ms必须是非负毫秒整数")
        if (
            isinstance(end_time_ms, bool)
            or not isinstance(end_time_ms, int)
            or end_time_ms < start_time_ms
        ):
            raise ValueError("end_time_ms必须是大于等于start_time_ms的毫秒整数")
        if (
            isinstance(max_pages, bool)
            or not isinstance(max_pages, int)
            or not 1 <= max_pages <= 100
        ):
            raise ValueError("max_pages必须是1到100之间的整数")

        cursor = start_time_ms
        combined = []
        pages = 0
        while cursor <= end_time_ms and pages < max_pages:
            result = self.fetch_klines(
                symbol,
                interval=interval,
                limit=limit,
                start_time_ms=cursor,
                end_time_ms=end_time_ms,
            )
            pages += 1
            if result["status"] != "success":
                return {
                    "status": "error",
                    "message": f"第{pages}页K线获取或完整性检查失败：{result.get('message', '未知错误')}",
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }

            page_data = result["data"]
            if not page_data:
                break
            if page_data[0]["open_time"] < cursor:
                return {
                    "status": "error",
                    "message": "分页响应早于请求游标，拒绝拼接",
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }
            if page_data[-1]["open_time"] > end_time_ms:
                return {
                    "status": "error",
                    "message": "分页响应超出请求结束时间，拒绝拼接",
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }

            if combined and page_data[0]["open_time"] <= combined[-1]["open_time"]:
                return {
                    "status": "error",
                    "message": "分页K线重复或时间倒退，拒绝拼接",
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }

            combined.extend(page_data)
            next_cursor = self._next_kline_open_time(
                page_data[-1]["open_time"], interval,
            )
            if next_cursor <= cursor:
                return {
                    "status": "error",
                    "message": "分页游标未向前推进，拒绝继续请求",
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }
            cursor = next_cursor

            if len(page_data) < limit:
                break

        if cursor <= end_time_ms and pages >= max_pages:
            return {
                "status": "error",
                "message": "达到最大分页次数，数据范围可能不完整",
                "symbol": symbol,
                "interval": interval,
                "pages": pages,
                "count": 0,
                "data": [],
            }

        if combined:
            now_ms = int(time.time() * 1000)
            integrity = self._validate_integrity(
                combined, interval, now_ms,
            )
            if not integrity["valid"]:
                return {
                    "status": "error",
                    "message": "跨页K线完整性检查失败：" + "；".join(integrity["errors"]),
                    "symbol": symbol,
                    "interval": interval,
                    "pages": pages,
                    "count": 0,
                    "data": [],
                }

        return {
            "status": "success",
            "message": "历史K线分页获取并完成跨页校验",
            "symbol": symbol,
            "interval": interval,
            "pages": pages,
            "count": len(combined),
            "data": combined,
        }

    def fetch_and_cache(
        self,
        symbol,
        interval="5m",
        limit=500,
    ):
        """获取、检查历史 K 线并整批写入统一缓存。"""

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

            # 完整性检查通过后，才整批写入缓存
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
            "message": "历史 K 线已检查并写入缓存",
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


class BinanceSpotKlineProvider(BinanceKlineProvider):
    """币安现货公开K线provider；复用相同的分页和完整性检查。"""

    def __init__(
        self, cache=None, timeout=10, *, max_retries=2,
        backoff_base_seconds=0.25,
    ):
        super().__init__(
            cache=cache,
            timeout=timeout,
            max_retries=max_retries,
            backoff_base_seconds=backoff_base_seconds,
            _base_url=SPOT_BASE_URL,
        )
