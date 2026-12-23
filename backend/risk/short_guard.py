
"""做空专项风险审核模块。

做空必须经过独立审核。
本模块只审核是否允许进入后续模拟交易流程，不执行下单。
"""

import math


MAX_SHORT_ATR_RATIO = 0.05
MAX_ALTCOIN_ATR_RATIO = 0.03


def _valid_number(value):
    """检查是否为有限数字，拒绝 bool。"""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def check_short_permission(
    trend_direction,
    structure_direction,
    volume_status,
    atr_ratio,
    is_altcoin=False,
    has_nearby_support=False,
):
    """做空专项审核。

    trend_direction:
        bullish / bearish / neutral

    structure_direction:
        bullish / bearish / range

    volume_status:
        high / above_average / normal / low

    atr_ratio:
        ATR占价格的比例，例如0.02表示2%。

    is_altcoin:
        是否为山寨币。

    has_nearby_support:
        入场价下方是否存在明显支撑区域。
    """

    # 1. 检查 ATR
    if not _valid_number(atr_ratio) or atr_ratio <= 0:
        return {
            "approved": False,
            "reason": "ATR 数据缺失或无效",
        }

    # 2. 检查趋势
    if trend_direction not in (
        "bullish",
        "bearish",
        "neutral",
    ):
        return {
            "approved": False,
            "reason": "趋势数据无效",
        }

    # 3. 检查市场结构
    if structure_direction not in (
        "bullish",
        "bearish",
        "range",
    ):
        return {
            "approved": False,
            "reason": "市场结构数据无效",
        }

    # 4. 检查成交量
    if volume_status not in (
        "high",
        "above_average",
        "normal",
        "low",
    ):
        return {
            "approved": False,
            "reason": "成交量数据不足或无效",
        }

    # 5. 检查布尔参数
    if not isinstance(is_altcoin, bool):
        return {
            "approved": False,
            "reason": "山寨币标记无效",
        }

    if not isinstance(has_nearby_support, bool):
        return {
            "approved": False,
            "reason": "支撑区域标记无效",
        }

    reasons = []

    # 6. 趋势必须明确看跌
    if trend_direction != "bearish":
        reasons.append("趋势没有明确转为空头")

    # 7. 市场结构必须确认看跌
    if structure_direction != "bearish":
        reasons.append("市场结构没有确认看跌")

    # 8. 成交量不能明显萎缩
    if volume_status == "low":
        reasons.append("成交量明显萎缩")

    # 9. 波动率限制
    if atr_ratio > MAX_SHORT_ATR_RATIO:
        reasons.append("市场波动率过高")

    # 10. 山寨币额外限制
    if is_altcoin and atr_ratio > MAX_ALTCOIN_ATR_RATIO:
        reasons.append("山寨币波动率超过3%，拒绝做空")

    # 11. 下方支撑风险
    if has_nearby_support:
        reasons.append("下方存在明显支撑区域，做空空间不足")

    if reasons:
        return {
            "approved": False,
            "reason": reasons,
        }

    return {
        "approved": True,
        "reason": [
            "趋势确认看跌",
            "市场结构确认看跌",
            "成交量条件通过",
            "波动率符合要求",
            "通过基础做空专项审核",
        ],
    }
