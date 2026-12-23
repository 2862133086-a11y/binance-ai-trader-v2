"""ATR 平均真实波幅分析模块。"""

import math


def _valid_number(value):
    """检查数值是否为有限数字，拒绝布尔值。"""
    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def calculate_atr(klines, period=14):
    """计算 Wilder ATR。"""

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if isinstance(period, bool) or not isinstance(period, int) or period <= 0:
        raise ValueError("ATR周期必须是正整数")

    if len(klines) < period + 1:
        return None

    true_ranges = []

    for index in range(1, len(klines)):
        current = klines[index]
        previous = klines[index - 1]

        if not isinstance(current, dict) or not isinstance(previous, dict):
            raise ValueError("K线格式错误")

        try:
            high = current["high"]
            low = current["low"]
            close = previous["close"]
        except KeyError as exc:
            raise ValueError("K线缺少必要价格字段") from exc

        if not all(_valid_number(v) for v in (high, low, close)):
            raise ValueError("K线价格必须是有限数字，不能是布尔值")

        high = float(high)
        low = float(low)
        close = float(close)

        if high <= 0 or low <= 0 or close <= 0:
            raise ValueError("K线价格必须大于零")

        if high < low:
            raise ValueError("最高价不能低于最低价")

        true_range = max(
            high - low,
            abs(high - close),
            abs(low - close),
        )

        true_ranges.append(true_range)

    if len(true_ranges) < period:
        return None

    atr = sum(true_ranges[:period]) / period

    for true_range in true_ranges[period:]:
        atr = (atr * (period - 1) + true_range) / period

    return round(atr, 8)


def calculate_atr_ratio(atr, current_price):
    """计算ATR占当前价格的比例。"""

    if not _valid_number(atr) or not _valid_number(current_price):
        raise ValueError("ATR和当前价格必须是有限数字，不能是布尔值")

    atr = float(atr)
    current_price = float(current_price)

    if atr < 0:
        raise ValueError("ATR不能小于零")

    if current_price <= 0:
        raise ValueError("当前价格必须大于零")

    return round(atr / current_price, 8)


def analyze_atr(klines, period=14):
    """执行完整ATR分析。"""

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if isinstance(period, bool) or not isinstance(period, int) or period <= 0:
        raise ValueError("ATR周期必须是正整数")

    if len(klines) < period + 1:
        return {
            "status": "insufficient_data",
            "atr": None,
            "atr_ratio": None,
            "current_price": None,
            "period": period,
        }

    atr = calculate_atr(klines, period)

    latest_kline = klines[-1]

    if not isinstance(latest_kline, dict):
        raise ValueError("最新K线格式错误")

    if "close" not in latest_kline:
        raise ValueError("最新K线缺少收盘价")

    current_price = latest_kline["close"]

    if not _valid_number(current_price):
        raise ValueError("当前价格必须是有限数字，不能是布尔值")

    current_price = float(current_price)

    if current_price <= 0:
        raise ValueError("当前价格必须大于零")

    atr_ratio = calculate_atr_ratio(atr, current_price)

    return {
        "status": "success",
        "atr": atr,
        "atr_ratio": atr_ratio,
        "current_price": current_price,
        "period": period,
    }
