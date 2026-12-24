"""现货/永续跨来源报价时间差与基差异常监测。"""

import math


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
