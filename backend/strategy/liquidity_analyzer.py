
"""流动性识别模块。

识别摆动高低点、等高点、等低点和潜在流动性区域。
本模块只提供市场结构参考，不单独产生交易信号。
"""

import math


def _extract_levels(points, latest_index):
    """提取有效且已经确认的摆动点价格。"""

    levels = []

    for point in points:
        try:
            if isinstance(point, dict):
                price = float(point["price"])

                # 如果有确认位置，只使用已经确认的摆动点
                confirmed_at = point.get("confirmed_at")

                if confirmed_at is not None:
                    confirmed_at = int(confirmed_at)

                    if confirmed_at > latest_index:
                        continue
            else:
                price = float(point)

        except (KeyError, TypeError, ValueError, OverflowError):
            continue

        if math.isfinite(price) and price > 0:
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
    """分析潜在买方和卖方流动性。

    参数：
        klines: 历史K线列表。
        swing_highs: 已确认摆动高点。
        swing_lows: 已确认摆动低点。
        tolerance: 等高点、等低点的相对价格容差。

    返回：
        buy_side_liquidity：潜在买方流动性价格。
        sell_side_liquidity：潜在卖方流动性价格。
        equal_highs：等高点区域。
        equal_lows：等低点区域。
    """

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

    try:
        tolerance = float(tolerance)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("容差必须是有效数字")

    if not math.isfinite(tolerance) or not 0 <= tolerance <= 0.05:
        raise ValueError("容差必须在0到5%之间")

    if not isinstance(klines[-1], dict):
        raise ValueError("最新K线格式错误")

    try:
        latest_close = float(klines[-1]["close"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("最新收盘价格式错误")

    if not math.isfinite(latest_close) or latest_close <= 0:
        raise ValueError("最新收盘价必须是有效正数")

    swing_highs = swing_highs or []
    swing_lows = swing_lows or []

    if not isinstance(swing_highs, list) or not isinstance(swing_lows, list):
        raise ValueError("摆动高低点必须是列表")

    latest_index = len(klines) - 1

    highs = _extract_levels(swing_highs, latest_index)
    lows = _extract_levels(swing_lows, latest_index)

    equal_highs = _find_equal_levels(highs, tolerance)
    equal_lows = _find_equal_levels(lows, tolerance)

    # 买方流动性：通常关注摆动高点上方
    buy_side = sorted(set(highs))

    # 卖方流动性：通常关注摆动低点下方
    sell_side = sorted(set(lows))

    nearest_high = min(
        (level for level in buy_side if level > latest_close),
        key=lambda level: level - latest_close,
        default=None,
    )

    nearest_low = min(
        (level for level in sell_side if level < latest_close),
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
