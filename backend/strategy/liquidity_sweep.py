"""已确认摆动点的流动性扫单/假突破研究识别。

只使用当前K线之前已经确认的摆动高低点；输出研究标签，不直接生成订单。
"""

import math

from backend.market_data.data_validator import validate_kline
from backend.strategy.market_structure import find_swing_points


def _valid_ratio(value, *, lower, upper, lower_open=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return False
    return (
        math.isfinite(number)
        and (number >= lower if lower_open else number > lower)
        and number <= upper
    )



def _cluster_levels(points, *, tolerance_ratio, min_points):
    """将已确认pivot按相近价格聚合为流动性区域。"""
    ordered = sorted(points, key=lambda point: point["price"])
    clusters = []
    for point in ordered:
        target = None
        for cluster in clusters:
            center = math.fsum(item["price"] for item in cluster) / len(cluster)
            if abs(point["price"] - center) / center <= tolerance_ratio:
                target = cluster
                break
        if target is None:
            clusters.append([point])
        else:
            target.append(point)

    result = []
    for cluster in clusters:
        if len(cluster) < min_points:
            continue
        prices = [item["price"] for item in cluster]
        result.append({
            "price_low": min(prices),
            "price_high": max(prices),
            "price_mid": math.fsum(prices) / len(prices),
            "points_count": len(cluster),
            "first_index": min(item["index"] for item in cluster),
            "last_index": max(item["index"] for item in cluster),
            "confirmed_at": max(item["confirmed_at"] for item in cluster),
        })
    return sorted(result, key=lambda item: item["confirmed_at"])


def analyze_liquidity_sweep(
    klines,
    *,
    left=2,
    right=2,
    volume_period=20,
    min_sweep_ratio=0.001,
    min_wick_ratio=0.35,
    min_volume_ratio=1.2,
    cluster_tolerance_ratio=0.001,
    min_cluster_points=2,
):
    """识别上破回落/下破收回的扫流动性形态。"""
    if not isinstance(klines, list) or len(klines) < 4:
        return {"status": "warmup", "signal": "none", "reason": "K线数量不足"}
    if (
        isinstance(volume_period, bool)
        or not isinstance(volume_period, int)
        or volume_period < 1
    ):
        raise ValueError("volume_period必须是正整数")
    if not _valid_ratio(min_sweep_ratio, lower=0, upper=0.05):
        raise ValueError("min_sweep_ratio必须大于0且不超过5%")
    if not _valid_ratio(min_wick_ratio, lower=0, upper=1, lower_open=False):
        raise ValueError("min_wick_ratio必须大于0且不超过1")
    if not _valid_ratio(min_volume_ratio, lower=0, upper=100, lower_open=True):
        raise ValueError("min_volume_ratio必须大于0且不超过100")

    if not _valid_ratio(cluster_tolerance_ratio, lower=0, upper=0.05):
        raise ValueError("cluster_tolerance_ratio必须大于0且不超过5%")
    if (
        isinstance(min_cluster_points, bool)
        or not isinstance(min_cluster_points, int)
        or min_cluster_points < 2
        or min_cluster_points > 20
    ):
        raise ValueError("min_cluster_points必须是2到20之间的整数")

    if len(klines) < volume_period + 1:
        return {
            "status": "warmup",
            "signal": "none",
            "reason": "成交量基准数据不足",
        }

    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"第{index + 1}根K线OHLCV无效")

    points = find_swing_points(klines, left=left, right=right)
    current_index = len(klines) - 1
    current = klines[-1]
    previous_volumes = [
        float(item["volume"])
        for item in klines[-volume_period - 1:-1]
    ]
    baseline = math.fsum(previous_volumes) / volume_period
    current_volume = float(current["volume"])
    volume_ratio = (
        current_volume / baseline if baseline > 0 else None
    )
    if volume_ratio is None or not math.isfinite(volume_ratio):
        return {
            "status": "warmup",
            "signal": "none",
            "reason": "历史成交量基准为零或无效",
        }

    high = float(current["high"])
    low = float(current["low"])
    open_price = float(current["open"])
    close = float(current["close"])
    candle_range = high - low
    if candle_range <= 0:
        return {
            "status": "success",
            "signal": "none",
            "reason": "当前K线振幅为零",
            "volume_ratio": volume_ratio,
        }

    upper_wick_ratio = (high - max(open_price, close)) / candle_range
    lower_wick_ratio = (min(open_price, close) - low) / candle_range

    confirmed_highs = [
        point for point in points["swing_highs"]
        if point["confirmed_at"] < current_index
    ]
    confirmed_lows = [
        point for point in points["swing_lows"]
        if point["confirmed_at"] < current_index
    ]
    latest_high = confirmed_highs[-1] if confirmed_highs else None
    latest_low = confirmed_lows[-1] if confirmed_lows else None
    high_clusters = _cluster_levels(
        confirmed_highs, tolerance_ratio=cluster_tolerance_ratio,
        min_points=min_cluster_points,
    )
    low_clusters = _cluster_levels(
        confirmed_lows, tolerance_ratio=cluster_tolerance_ratio,
        min_points=min_cluster_points,
    )

    bearish_cluster = next((
        zone for zone in reversed(high_clusters)
        if high > zone["price_high"] * (1 + min_sweep_ratio)
        and close < zone["price_low"]
    ), None)
    bullish_cluster = next((
        zone for zone in reversed(low_clusters)
        if low < zone["price_low"] * (1 - min_sweep_ratio)
        and close > zone["price_high"]
    ), None)
    bearish = (
        (bearish_cluster is not None or (
            latest_high is not None
            and high > latest_high["price"] * (1 + min_sweep_ratio)
            and close < latest_high["price"]
        ))
        and upper_wick_ratio >= min_wick_ratio
        and volume_ratio >= min_volume_ratio
    )
    bullish = (
        (bullish_cluster is not None or (
            latest_low is not None
            and low < latest_low["price"] * (1 - min_sweep_ratio)
            and close > latest_low["price"]
        ))
        and lower_wick_ratio >= min_wick_ratio
        and volume_ratio >= min_volume_ratio
    )

    if bearish and bullish:
        signal = "ambiguous_sweep"
        reason = "同一根K线同时扫过已确认高低点，方向不明确"
    elif bearish:
        signal = "bearish_sweep"
        reason = "上破已确认摆动高点后收回，伴随长上影和放量"
    elif bullish:
        signal = "bullish_sweep"
        reason = "下破已确认摆动低点后收回，伴随长下影和放量"
    else:
        signal = "none"
        reason = "未发现满足阈值的确认摆动点扫单形态"

    return {
        "status": "success",
        "signal": signal,
        "reason": reason,
        "volume_ratio": round(volume_ratio, 6),
        "upper_wick_ratio": round(upper_wick_ratio, 6),
        "lower_wick_ratio": round(lower_wick_ratio, 6),
        "swept_swing_high": (
            {
                "index": latest_high["index"],
                "confirmed_at": latest_high["confirmed_at"],
                "price": latest_high["price"],
            } if bearish and latest_high is not None else None
        ),
        "swept_swing_low": (
            {
                "index": latest_low["index"],
                "confirmed_at": latest_low["confirmed_at"],
                "price": latest_low["price"],
            } if bullish and latest_low is not None else None
        ),
        "liquidity_clusters": {
            "swing_highs": high_clusters,
            "swing_lows": low_clusters,
        },
        "swept_cluster": (
            {"side": "high", **bearish_cluster} if bearish and bearish_cluster
            else {"side": "low", **bullish_cluster} if bullish and bullish_cluster
            else None
        ),
        "lookahead_safe": True,
        "executable_signal": False,
    }
