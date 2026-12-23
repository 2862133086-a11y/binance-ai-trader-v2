
"""AI 综合交易决策模块。

综合趋势、ATR、市场结构、流动性和成交量，
输出 LONG、SHORT 或 HOLD。

本模块只产生交易方向，不执行真实下单。
LONG 和 SHORT 后续仍必须经过风险审核。
"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _hold(reason):
    """统一返回观望结果。"""
    return {
        "decision": "HOLD",
        "reasons": [reason],
    }


def make_decision(trend, atr, structure, liquidity, volume):
    """综合分析市场数据，生成交易方向。"""

    # 1. 检查输入数据格式
    inputs = {
        "trend": trend,
        "atr": atr,
        "structure": structure,
        "liquidity": liquidity,
        "volume": volume,
    }

    for name, data in inputs.items():
        if not isinstance(data, dict):
            return _hold(f"{name} 数据格式错误，暂不交易")

    # 2. 检查趋势
    trend_direction = trend.get("direction")

    if trend_direction not in (
        "bullish", "bearish", "neutral"
    ):
        return _hold("趋势数据无效或不足")

    # 3. 检查 ATR
    atr_ratio = atr.get("atr_ratio")

    if not _valid_number(atr_ratio) or atr_ratio < 0:
        return _hold("ATR 数据缺失或无效")

    if atr_ratio == 0:
        return _hold("ATR 为零，无法判断市场波动")

    if atr_ratio > 0.05:
        return _hold("市场波动率过高，暂不交易")

    # 4. 检查市场结构
    structure_direction = structure.get("direction")

    if structure_direction not in (
        "bullish", "bearish", "neutral", "range"
    ):
        return _hold("市场结构数据无效或不足")

    # 5. 检查成交量
    volume_status = volume.get("status")

    if volume_status not in (
        "high", "above_average", "normal", "low"
    ):
        return _hold("成交量数据不足或无效")

    if volume_status == "low":
        return _hold("成交量明显萎缩，暂不交易")

    # 6. 检查流动性数据
    if liquidity.get("status") != "success":
        return _hold("流动性分析未成功，暂不交易")

    current_price = liquidity.get("latest_close")

    if not _valid_number(current_price) or current_price <= 0:
        return _hold("流动性参考价格无效")

    buy_levels = liquidity.get("buy_side_liquidity")
    sell_levels = liquidity.get("sell_side_liquidity")

    if not isinstance(buy_levels, list) or not isinstance(sell_levels, list):
        return _hold("流动性价位数据格式错误")

    # 检查流动性价位是否有效
    for level in buy_levels + sell_levels:
        if not _valid_number(level) or level <= 0:
            return _hold("发现无效流动性价位")

    nearest_buy = liquidity.get("nearest_buy_side")
    nearest_sell = liquidity.get("nearest_sell_side")

    if nearest_buy is not None:
        if not _valid_number(nearest_buy) or nearest_buy <= current_price:
            return _hold("上方买方流动性价位无效")

    if nearest_sell is not None:
        if not _valid_number(nearest_sell) or nearest_sell >= current_price:
            return _hold("下方卖方流动性价位无效")

    # 7. 计算流动性附近的可用空间
    # ATR 用于衡量附近价位是否过于接近
    atr_distance = current_price * atr_ratio
    minimum_space = atr_distance * 0.5

    # 8. 做多条件
    if (
        trend_direction == "bullish"
        and structure_direction == "bullish"
    ):
        if nearest_buy is None:
            return _hold("上方没有明确的流动性参考价位")

        distance = nearest_buy - current_price

        if distance <= minimum_space:
            return _hold("上方流动性区域过近，做多空间不足")

        return {
            "decision": "LONG",
            "reasons": [
                "趋势方向看涨",
                "市场结构确认看涨",
                "成交量条件通过",
                "上方流动性空间满足基础要求",
            ],
            "atr_ratio": atr_ratio,
            "volume_status": volume_status,
            "trend_direction": trend_direction,
            "structure_direction": structure_direction,
            "current_price": current_price,
            "liquidity_target": nearest_buy,
        }

    # 9. 做空条件
    if (
        trend_direction == "bearish"
        and structure_direction == "bearish"
    ):
        if nearest_sell is None:
            return _hold("下方没有明确的流动性参考价位")

        distance = current_price - nearest_sell

        if distance <= minimum_space:
            return _hold("下方潜在支撑或流动性区域过近，做空空间不足")

        return {
            "decision": "SHORT",
            "reasons": [
                "趋势方向看跌",
                "市场结构确认看跌",
                "成交量条件通过",
                "下方流动性空间满足基础要求",
                "仍需通过做空专项风险审核",
            ],
            "atr_ratio": atr_ratio,
            "volume_status": volume_status,
            "trend_direction": trend_direction,
            "structure_direction": structure_direction,
            "current_price": current_price,
            "liquidity_target": nearest_sell,
        }

    # 10. 其他情况一律观望
    return _hold("趋势与市场结构没有形成一致方向，继续观望")
