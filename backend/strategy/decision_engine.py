
"""AI 综合交易决策模块。

综合趋势、ATR、市场结构、流动性和成交量，
输出 LONG、SHORT 或 HOLD。

本模块只产生交易方向，不执行真实下单。
LONG 和 SHORT 后续仍必须经过风险审核。
"""

import math


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool 和无法转换的极大整数。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _hold(reason):
    """统一返回观望结果。"""
    return {
        "decision": "HOLD",
        "reasons": [reason],
    }


def _valid_levels(levels):
    """检查流动性价位列表。"""
    if not isinstance(levels, list) or not levels:
        return False

    return all(
        _valid_number(level) and level > 0
        for level in levels
    )


def _make_core_decision(trend, atr, structure, liquidity, volume):
    """综合分析市场数据，生成交易方向。"""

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

    # 1. 趋势检查
    trend_direction = trend.get("direction")

    if trend_direction not in ("bullish", "bearish", "neutral"):
        return _hold("趋势数据无效或不足")

    # 2. ATR 波动率检查
    atr_ratio = atr.get("atr_ratio")

    if not _valid_number(atr_ratio) or atr_ratio < 0:
        return _hold("ATR 数据缺失或无效")

    if atr_ratio == 0:
        return _hold("ATR 为零，无法判断市场波动")

    if atr_ratio > 0.05:
        return _hold("市场波动率过高，暂不交易")

    # 3. 市场结构检查
    structure_direction = structure.get("direction")

    if structure_direction not in (
        "bullish",
        "bearish",
        "neutral",
        "range",
    ):
        return _hold("市场结构数据无效或不足")

    # 4. 成交量检查
    volume_status = volume.get("status")

    if volume_status not in (
        "high",
        "above_average",
        "normal",
        "low",
    ):
        return _hold("成交量数据不足或无效")

    if volume_status == "low":
        return _hold("成交量明显萎缩，暂不交易")

    # 5. 流动性检查
    if liquidity.get("status") != "success":
        return _hold("流动性分析未成功，暂不交易")

    current_price = liquidity.get("latest_close")

    if not _valid_number(current_price) or current_price <= 0:
        return _hold("流动性参考价格无效")

    buy_levels = liquidity.get("buy_side_liquidity")
    sell_levels = liquidity.get("sell_side_liquidity")

    if not _valid_levels(buy_levels):
        return _hold("上方买方流动性价位数据无效")

    if not _valid_levels(sell_levels):
        return _hold("下方卖方流动性价位数据无效")

    # 检查流动性价位是否位于正确方向
    if any(level <= current_price for level in buy_levels):
        return _hold("上方买方流动性列表包含无效价位")

    if any(level >= current_price for level in sell_levels):
        return _hold("下方卖方流动性列表包含无效价位")

    nearest_buy = liquidity.get("nearest_buy_side")
    nearest_sell = liquidity.get("nearest_sell_side")

    # 最近买方流动性必须存在于对应列表中
    if not _valid_number(nearest_buy):
        return _hold("最近上方买方流动性价位无效")

    if nearest_buy <= current_price:
        return _hold("上方买方流动性价位无效")

    if nearest_buy not in buy_levels:
        return _hold("最近买方流动性价位与列表不一致")

    if nearest_buy != min(buy_levels):
        return _hold("最近买方流动性价位不是距离当前价格最近的上方价位")

    # 最近卖方流动性必须存在于对应列表中
    if not _valid_number(nearest_sell):
        return _hold("最近下方卖方流动性价位无效")

    if nearest_sell >= current_price:
        return _hold("下方卖方流动性价位无效")

    if nearest_sell not in sell_levels:
        return _hold("最近卖方流动性价位与列表不一致")

    if nearest_sell != max(sell_levels):
        return _hold("最近卖方流动性价位不是距离当前价格最近的下方价位")

    # 6. 计算最小交易空间
    try:
        atr_distance = float(current_price) * float(atr_ratio)
        minimum_space = atr_distance * 0.5
    except (OverflowError, TypeError, ValueError):
        return _hold("交易空间计算异常")

    if not math.isfinite(atr_distance) or not math.isfinite(minimum_space):
        return _hold("交易空间计算结果无效")

    if atr_distance <= 0 or minimum_space <= 0:
        return _hold("交易空间不足，暂不交易")

    # 7. 看涨条件：趋势与市场结构必须一致
    if (
        trend_direction == "bullish"
        and structure_direction == "bullish"
    ):
        distance = float(nearest_buy) - float(current_price)

        if not math.isfinite(distance) or distance <= minimum_space:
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

    # 8. 看跌条件：趋势与市场结构必须一致
    if (
        trend_direction == "bearish"
        and structure_direction == "bearish"
    ):
        distance = float(current_price) - float(nearest_sell)

        if not math.isfinite(distance) or distance <= minimum_space:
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

    # 9. 其他情况全部观望
    return _hold("趋势与市场结构没有形成一致方向，继续观望")



def make_decision(
    trend, atr, structure, liquidity, volume, *, pattern_evidence=None,
):
    """Return the core decision with optional strictly advisory pattern context.

    Pattern evidence is metadata only: it cannot change the decision, reasons,
    risk limits, or execution permissions. The core decision is computed first.
    """
    result = _make_core_decision(trend, atr, structure, liquidity, volume)
    if pattern_evidence is None:
        return result

    if isinstance(pattern_evidence, dict):
        candidates = [pattern_evidence]
    elif isinstance(pattern_evidence, list) and len(pattern_evidence) <= 8:
        candidates = pattern_evidence
    else:
        candidates = []

    allowed_fields = (
        "pattern", "status", "direction", "signal", "reason",
        "breakout_level", "invalidation_level", "volume_ratio",
        "structure_id",
    )
    safe_candidates = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        item = {}
        for field in allowed_fields:
            value = candidate.get(field)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                if isinstance(value, float) and not math.isfinite(value):
                    continue
                item[field] = value
        if item:
            safe_candidates.append(item)

    result = dict(result)
    result["pattern_context"] = {
        "role": "advisory_only",
        "used_for_direction": False,
        "used_for_order_authority": False,
        "candidates": safe_candidates,
    }
    return result
