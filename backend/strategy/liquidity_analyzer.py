"""流动性识别模块。

识别摆动高低点、等高点、等低点和潜在流动性区域。
本模块只提供市场结构参考，不单独产生交易信号。
"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝布尔值。"""
    if isinstance(value, bool):
        return False

    if not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


def _extract_levels(points, latest_index):
    """提取有效且已经确认的摆动点价格。"""

    levels = []

    for point in points:
        try:
            if isinstance(point, dict):
                price = point["price"]
                confirmed_at = point.get("confirmed_at")

                if confirmed_at is not None:
                    if (
                        isinstance(confirmed_at, bool)
                        or not isinstance(confirmed_at, int)
                        or confirmed_at < 0
                    ):
                        continue

                    if confirmed_at > latest_index:
                        continue
            else:
                price = point

        except (KeyError, TypeError):
            continue

        if not _valid_number(price):
            continue

        price = float(price)

        if price > 0:
            levels.append(price)

    return sorted(set(levels))


def _find_equal_levels(levels, tolerance):
    """识别价格接近的等高点或等低点区域。"""

    clusters = []

    for level in levels:
        matched = False

        for cluster in clusters:
            reference = sum(cluster) / len(cluster)

            if abs(level - reference) / reference <= tolerance:
                cluster.append(level)
                matched = True
                break

        if not matched:
            clusters.append([level])

    return [
        {
            "levels": cluster,
            "price": round(sum(cluster) / len(cluster), 8),
            "count": len(cluster),
        }
        for cluster in clusters
        if len(cluster) >= 2
    ]


def analyze_liquidity(
    klines,
    swing_highs=None,
    swing_lows=None,
    tolerance=0.002,
):
    """分析潜在买方和卖方流动性。"""

    if not isinstance(klines, list):
        raise ValueError("K线数据必须是列表")

    if not klines:
        return {
            "status": "insufficient_data",
            "buy_side_liquidity": [],
            "sell_side_liquidity": [],
            "equal_highs": [],
            "equal_lows": [],
        }

    if not _valid_number(tolerance):
        raise ValueError("容差必须是有效数字")

    tolerance = float(tolerance)

    if not 0 <= tolerance <= 0.05:
        raise ValueError("容差必须在0到5%之间")

    if not isinstance(klines[-1], dict):
        raise ValueError("最新K线格式错误")

    if "close" not in klines[-1]:
        raise ValueError("最新K线缺少收盘价")

    latest_close = klines[-1]["close"]

    if not _valid_number(latest_close):
        raise ValueError("最新收盘价必须是有效数字")

    latest_close = float(latest_close)

    if latest_close <= 0:
        raise ValueError("最新收盘价必须大于零")

    if swing_highs is None:
        swing_highs = []

    if swing_lows is None:
        swing_lows = []

    if not isinstance(swing_highs, list) or not isinstance(swing_lows, list):
        raise ValueError("摆动高低点必须是列表")

    latest_index = len(klines) - 1

    highs = _extract_levels(swing_highs, latest_index)
    lows = _extract_levels(swing_lows, latest_index)

    equal_highs = _find_equal_levels(highs, tolerance)
    equal_lows = _find_equal_levels(lows, tolerance)

    # 买方流动性只保留当前价格上方的止损/突破区域；
    # 卖方流动性只保留当前价格下方的区域。
    # 不能把价格另一侧的历史摆动点混入对应列表。
    buy_side = sorted(
        level for level in set(highs)
        if level > latest_close
    )
    sell_side = sorted(
        level for level in set(lows)
        if level < latest_close
    )

    nearest_high = min(
        buy_side,
        key=lambda level: level - latest_close,
        default=None,
    )

    nearest_low = min(
        sell_side,
        key=lambda level: latest_close - level,
        default=None,
    )

    return {
        "status": "success",
        "latest_close": latest_close,
        "buy_side_liquidity": buy_side,
        "sell_side_liquidity": sell_side,
        "equal_highs": equal_highs,
        "equal_lows": equal_lows,
        "nearest_buy_side": nearest_high,
        "nearest_sell_side": nearest_low,
    }
