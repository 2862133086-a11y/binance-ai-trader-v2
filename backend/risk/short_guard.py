"""做空专项风险审核模块。"""


def check_short_permission(
    trend_direction,
    structure_direction,
    volume_status,
    atr_ratio,
    is_altcoin=False,
    has_nearby_support=False,
):
    """
    做空专项审核。

    trend_direction:
        bullish / bearish / neutral

    structure_direction:
        bullish / bearish / range

    volume_status:
        high / above_average / normal / low

    atr_ratio:
        ATR占价格的比例，例如 0.02 表示 2%

    is_altcoin:
        是否为山寨币

    has_nearby_support:
        入场价下方是否存在明显支撑区域。
    """

    # 基础参数检查
    if not isinstance(atr_ratio, (int, float)) or atr_ratio < 0:
        return {
            "approved": False,
            "reason": "ATR 数据无效",
        }

    if trend_direction not in ("bullish", "bearish", "neutral"):
        return {
            "approved": False,
            "reason": "趋势数据无效",
        }

    if structure_direction not in ("bullish", "bearish", "range"):
        return {
            "approved": False,
            "reason": "市场结构数据无效",
        }

    if volume_status not in (
        "high",
        "above_average",
        "normal",
        "low",
    ):
        return {
            "approved": False,
            "reason": "成交量数据无效",
        }

    if not isinstance(is_altcoin, bool):
        return {
            "approved": False,
            "reason": "山寨币标记无效",
        }

    if not isinstance(has_nearby_support, bool):
        return {
            "approved": False,
            "reason": "支撑区域数据无效",
        }

    reasons = []

    # 趋势必须明确看跌
    if trend_direction != "bearish":
        reasons.append("趋势没有明确转为空头")

    # 市场结构必须偏空
    if structure_direction != "bearish":
        reasons.append("市场结构没有确认看跌")

    # 成交量不能明显萎缩
    if volume_status == "low":
        reasons.append("成交量明显萎缩")

    # 波动率过高时不做空
    if atr_ratio > 0.05:
        reasons.append("市场波动率过高")

    # 山寨币采用更严格的审核
    if is_altcoin and atr_ratio > 0.03:
        reasons.append("山寨币波动率超过限制")

    # 入场价下方存在明显支撑时谨慎做空
    if has_nearby_support:
        reasons.append("下方存在明显支撑区域")

    if reasons:
        return {
            "approved": False,
            "reason": reasons,
        }

    return {
        "approved": True,
        "reason": ["通过基础做空专项审核"],
    }
