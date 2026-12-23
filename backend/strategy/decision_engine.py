"""AI 综合交易决策模块。

综合趋势、ATR、市场结构、流动性和成交量，
输出 LONG、SHORT 或 HOLD。
"""


def make_decision(
    trend,
    atr,
    structure,
    liquidity,
    volume,
):
    """
    参数使用统一的数据格式：

    trend:
        {"direction": "bullish" / "bearish" / "neutral"}

    atr:
        {"atr_ratio": 数值}

    structure:
        {"direction": "bullish" / "bearish" / "range"}

    liquidity:
        {"buy_side_liquidity": [], "sell_side_liquidity": []}

    volume:
        {"status": "high" / "above_average" / "normal" / "low"}

    注意：这些是决策模块要求的标准输入格式，
    后续需要将各分析模块的实际输出适配到这个格式。
    """

    trend_direction = trend.get("direction", "neutral")
    atr_ratio = float(atr.get("atr_ratio", 0))
    structure_direction = structure.get("direction", "range")
    volume_status = volume.get("status", "normal")

    # 默认观望
    decision = "HOLD"
    reasons = []

    # 基础数据检查
    if atr_ratio < 0:
        return {
            "decision": "HOLD",
            "reasons": ["ATR 比例数据无效"],
        }

    # 波动率过高时不轻易开仓
    if atr_ratio > 0.05:
        return {
            "decision": "HOLD",
            "reasons": ["市场波动率过高，暂不交易"],
        }

    # 做多条件
    long_conditions = (
        trend_direction == "bullish"
        and structure_direction == "bullish"
        and volume_status != "low"
    )

    # 做空条件
    short_conditions = (
        trend_direction == "bearish"
        and structure_direction == "bearish"
        and volume_status != "low"
    )

    if long_conditions:
        decision = "LONG"
        reasons.append("趋势方向看涨")
        reasons.append("市场结构看涨")
        reasons.append("成交量没有明显萎缩")

    elif short_conditions:
        decision = "SHORT"
        reasons.append("趋势方向看跌")
        reasons.append("市场结构看跌")
        reasons.append("成交量没有明显萎缩")

    else:
        reasons.append("趋势、市场结构或成交量条件不满足")
        reasons.append("暂时观望，等待更明确的信号")

    return {
        "decision": decision,
        "reasons": reasons,
        "atr_ratio": atr_ratio,
        "volume_status": volume_status,
        "trend_direction": trend_direction,
        "structure_direction": structure_direction,
    }
