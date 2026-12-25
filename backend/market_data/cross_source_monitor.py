"""现货/永续跨来源报价时间差与基差异常监测。"""

import math
import time


def compare_cross_source_quotes(
    spot_quote,
    perpetual_quote,
    *,
    max_timestamp_skew_ms=10_000,
    max_basis_deviation_rate=0.05,
):
    for label, quote in (
        ("spot_quote", spot_quote),
        ("perpetual_quote", perpetual_quote),
    ):
        if not isinstance(quote, dict):
            raise ValueError(f"{label}必须是对象")
        symbol = quote.get("symbol")
        if (
            not isinstance(symbol, str) or not symbol
            or symbol != symbol.strip().upper()
            or not symbol.isalnum() or len(symbol) > 30
        ):
            raise ValueError(f"{label}交易对无效")
        price = quote.get("price")
        timestamp = quote.get("timestamp_ms")
        if isinstance(price, bool) or not isinstance(price, (int, float)):
            raise ValueError(f"{label}价格无效")
        try:
            numeric_price = float(price)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{label}价格必须是正有限数") from None
        if not math.isfinite(numeric_price) or numeric_price <= 0:
            raise ValueError(f"{label}价格必须是正有限数")
        if (
            isinstance(timestamp, bool) or not isinstance(timestamp, int)
            or timestamp <= 0
        ):
            raise ValueError(f"{label}时间戳无效")

    if spot_quote["symbol"] != perpetual_quote["symbol"]:
        raise ValueError("现货与永续交易对不匹配")
    if (
        isinstance(max_timestamp_skew_ms, bool)
        or not isinstance(max_timestamp_skew_ms, int)
        or not 1 <= max_timestamp_skew_ms <= 60_000
    ):
        raise ValueError("max_timestamp_skew_ms必须在1到60000之间")
    if (
        isinstance(max_basis_deviation_rate, bool)
        or not isinstance(max_basis_deviation_rate, (int, float))
    ):
        raise ValueError("max_basis_deviation_rate必须在0到50%之间")
    try:
        basis_limit = float(max_basis_deviation_rate)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("max_basis_deviation_rate必须在0到50%之间") from None
    if not math.isfinite(basis_limit) or not 0 < basis_limit <= 0.5:
        raise ValueError("max_basis_deviation_rate必须在0到50%之间")

    spot_price = float(spot_quote["price"])
    perpetual_price = float(perpetual_quote["price"])
    skew_ms = abs(
        spot_quote["timestamp_ms"] - perpetual_quote["timestamp_ms"]
    )
    basis_rate = perpetual_price / spot_price - 1.0
    if not math.isfinite(basis_rate):
        raise ValueError("跨市场基差计算溢出")
    alerts = []
    if abs(basis_rate) > basis_limit:
        alerts.append("basis_deviation")
    if skew_ms > max_timestamp_skew_ms:
        return {
            "status": "stale",
            "symbol": spot_quote["symbol"],
            "source_timestamp_skew_ms": skew_ms,
            "basis_rate": basis_rate,
            "basis_bps": basis_rate * 10_000,
            "alerts": alerts + ["source_timestamp_skew"],
        }
    return {
        "status": "success",
        "symbol": spot_quote["symbol"],
        "source_timestamp_skew_ms": skew_ms,
        "basis_rate": basis_rate,
        "basis_bps": basis_rate * 10_000,
        "alerts": alerts,
    }



class CrossSourcePriceGuard:
    """在模拟开仓前检查现货/永续报价同步性、时效和基差偏离。"""

    def __init__(
        self,
        *,
        max_timestamp_skew_ms=10_000,
        max_quote_age_ms=5_000,
        max_basis_deviation_rate=0.05,
        clock=None,
    ):
        if (
            isinstance(max_quote_age_ms, bool)
            or not isinstance(max_quote_age_ms, int)
            or not 1 <= max_quote_age_ms <= 60_000
        ):
            raise ValueError("max_quote_age_ms必须在1到60000之间")
        if clock is not None and not callable(clock):
            raise ValueError("clock必须可调用")
        # Reuse the comparison function's strict threshold validation.
        compare_cross_source_quotes(
            {"symbol": "BTCUSDT", "price": 1, "timestamp_ms": 1},
            {"symbol": "BTCUSDT", "price": 1, "timestamp_ms": 1},
            max_timestamp_skew_ms=max_timestamp_skew_ms,
            max_basis_deviation_rate=max_basis_deviation_rate,
        )
        self.max_timestamp_skew_ms = max_timestamp_skew_ms
        self.max_quote_age_ms = max_quote_age_ms
        self.max_basis_deviation_rate = float(max_basis_deviation_rate)
        self._clock = clock or (lambda: int(time.time() * 1000))

    def check(self, spot_quote, perpetual_quote, *, now_ms=None):
        """返回 allowed、原因和比较证据；任何数据异常均禁止开仓。"""
        if now_ms is None:
            try:
                now_ms = self._clock()
            except Exception:
                now_ms = None
        if (
            isinstance(now_ms, bool)
            or not isinstance(now_ms, int)
            or now_ms <= 0
        ):
            return {
                "allowed": False,
                "reason": "跨源报价检查时钟无效，禁止开仓",
                "comparison": None,
            }

        try:
            comparison = compare_cross_source_quotes(
                spot_quote,
                perpetual_quote,
                max_timestamp_skew_ms=self.max_timestamp_skew_ms,
                max_basis_deviation_rate=self.max_basis_deviation_rate,
            )
        except (TypeError, ValueError, OverflowError) as error:
            return {
                "allowed": False,
                "reason": f"跨源报价无效，禁止开仓：{error}",
                "comparison": None,
            }

        timestamps = {
            "spot": spot_quote["timestamp_ms"],
            "perpetual": perpetual_quote["timestamp_ms"],
        }
        ages = {
            source: now_ms - timestamp
            for source, timestamp in timestamps.items()
        }
        stale_sources = [
            source
            for source, age in ages.items()
            if age < 0 or age > self.max_quote_age_ms
        ]
        reasons = []
        if comparison["status"] != "success":
            reasons.append("现货与永续报价时间差超限")
        if stale_sources:
            reasons.append("跨源报价已过期或时间戳位于未来")
        if "basis_deviation" in comparison["alerts"]:
            reasons.append("现货/永续基差偏离阈值")

        return {
            "allowed": not reasons,
            "reason": "；".join(reasons) if reasons else "跨源报价检查通过",
            "comparison": comparison,
            "quote_age_ms": ages,
            "stale_sources": stale_sources,
            "max_quote_age_ms": self.max_quote_age_ms,
        }
