
"""ATR 平均真实波幅分析模块。"""

import math


def calculate_atr(klines, period=14):
    """根据历史K线计算ATR，使用Wilder平滑算法。"""

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if (
        not isinstance(period, int)
        or isinstance(period, bool)
        or period <= 0
    ):
        raise ValueError("ATR周期必须是正整数")

    if len(klines) < period + 1:
        return None

    true_ranges = []

    for index in range(1, len(klines)):
        current = klines[index]
        previous = klines[index - 1]

        if not isinstance(current, dict) or not isinstance(previous, dict):
            raise ValueError("K线数据格式错误")

        try:
            high = float(current["high"])
            low = float(current["low"])
            previous_close = float(previous["close"])
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError("K线数据格式错误")

        prices = [high, low, previous_close]

        if any(not math.isfinite(value) or value <= 0 for value in prices):
            raise ValueError("K线价格必须是有效正数")

        if high < low:
            raise ValueError("最高价不能低于最低价")

        true_range = max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close),
        )

        if not math.isfinite(true_range):
            raise ValueError("真实波幅计算结果无效")

        true_ranges.append(true_range)

    # 使用前 period 个真实波幅计算初始 ATR
    atr = sum(true_ranges[:period]) / period

    # Wilder 平滑
    for value in true_ranges[period:]:
        atr = (atr * (period - 1) + value) / period

    return round(atr, 8)


def calculate_atr_ratio(atr, current_price):
    """计算 ATR 占当前价格的比例。

    例如：
    0.02 表示 ATR 占价格的 2%。
    """

    try:
        atr = float(atr)
        current_price = float(current_price)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("ATR和当前价格必须是数字")

    if not math.isfinite(atr) or atr < 0:
        raise ValueError("ATR必须是有效的非负数")

    if not math.isfinite(current_price) or current_price <= 0:
        raise ValueError("当前价格必须是有效正数")

    return round(atr / current_price, 8)


def analyze_atr(klines, period=14):
    """综合计算 ATR 和 ATR 比例。

    返回格式与决策引擎的 atr_ratio 字段兼容。
    """

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if len(klines) < period + 1:
        return {
            "status": "insufficient_data",
            "atr": None,
            "atr_ratio": None,
        }

    atr = calculate_atr(klines, period)

    if atr is None:
        return {
            "status": "insufficient_data",
            "atr": None,
            "atr_ratio": None,
        }

    try:
        current_price = float(klines[-1]["close"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("最新K线收盘价格式错误")

    atr_ratio = calculate_atr_ratio(atr, current_price)

    return {
        "status": "success",
        "atr": atr,
        "atr_ratio": atr_ratio,
        "current_price": current_price,
        "period": period,
    }
