"""流动性识别模块。

识别近期摆动高低点附近的潜在流动性区域，
为交易策略提供参考，不单独产生交易信号。
"""


def analyze_liquidity(
    klines,
    swing_highs=None,
    swing_lows=None,
    tolerance=0.002,
):
    """
    分析近期高低点附近的潜在流动性。

    参数：
        klines: K线列表，每根K线包含 high、low、close。
        swing_highs: 已确认的摆动高点列表。
        swing_lows: 已确认的摆动低点列表。
        tolerance: 判断价格接近程度的比例，默认0.2%。

    返回：
        包含潜在买方和卖方流动性区域的字典。
    """
    if not klines:
        return {
            "buy_side_liquidity": [],
            "sell_side_liquidity": [],
        }

    if tolerance < 0:
        raise ValueError("tolerance 不能小于 0")

    swing_highs = swing_highs or []
    swing_lows = swing_lows or []

    latest_close = float(klines[-1]["close"])

    if latest_close <= 0:
        raise ValueError("最新收盘价必须大于 0")

    buy_side = []
    sell_side = []

    # 摆动高点附近：潜在买方流动性
    for level in swing_highs:
        level = float(level)

        if level > 0 and abs(level - latest_close) / latest_close <= tolerance:
            buy_side.append(level)

    # 摆动低点附近：潜在卖方流动性
    for level in swing_lows:
        level = float(level)

        if level > 0 and abs(level - latest_close) / latest_close <= tolerance:
            sell_side.append(level)

    return {
        "buy_side_liquidity": sorted(set(buy_side)),
        "sell_side_liquidity": sorted(set(sell_side)),
    }
