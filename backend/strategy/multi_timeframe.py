"""多时间周期趋势融合。

只使用各周期已收盘K线；任何周期缺失、过期、时间倒退或方向冲突，
均返回 HOLD 解释，不猜测缺失数据，也不直接生成订单。
"""

from backend.market_data.kline_integrity_checker import (
    INTERVAL_MS,
    KlineIntegrityChecker,
)
from backend.strategy.trend_analyzer import analyze_trend


_EXTRA_INTERVAL_MS = {
    "3d": 259_200_000,
    "1w": 604_800_000,
}


def _interval_ms(interval):
    if interval in _EXTRA_INTERVAL_MS:
        return _EXTRA_INTERVAL_MS[interval]
    return INTERVAL_MS.get(interval)


def analyze_multi_timeframe(
    base_interval,
    base_klines,
    timeframe_klines,
    *,
    current_time=None,
    short_period=20,
    long_period=50,
    max_staleness_intervals=2,
):
    """核对更高周期趋势是否与基础周期方向一致。

    timeframe_klines格式为{周期: 已收盘K线列表}。
    传入的周期必须严格高于base_interval。所有K线必须通过完整性检查，
    且高周期最后收盘时间不能晚于基础周期最后收盘时间。
    """
    base_ms = _interval_ms(base_interval)
    if base_ms is None:
        return {"status": "hold", "reason": "基础周期不受支持"}

    if not isinstance(base_klines, list) or not base_klines:
        return {"status": "hold", "reason": "基础周期K线缺失"}

    if not isinstance(timeframe_klines, dict) or not timeframe_klines:
        return {"status": "hold", "reason": "高周期确认数据缺失"}

    if (
        isinstance(max_staleness_intervals, bool)
        or not isinstance(max_staleness_intervals, int)
        or not 1 <= max_staleness_intervals <= 10
    ):
        return {"status": "hold", "reason": "高周期最大陈旧区间参数无效"}

    try:
        base_check = KlineIntegrityChecker(base_interval).check(
            base_klines, current_time=current_time,
        )
    except (TypeError, ValueError, OverflowError) as error:
        return {"status": "hold", "reason": f"基础周期完整性检查失败：{error}"}

    if not base_check.get("valid"):
        return {"status": "hold", "reason": "基础周期K线不完整"}

    base_close_time = base_klines[-1].get("close_time")
    if (
        isinstance(base_close_time, bool)
        or not isinstance(base_close_time, int)
        or base_close_time < 0
    ):
        return {"status": "hold", "reason": "基础周期最后收盘时间无效"}

    try:
        base_trend = analyze_trend(
            [item["close"] for item in base_klines],
            short_period=short_period,
            long_period=long_period,
        )
    except (ArithmeticError, KeyError, TypeError, ValueError) as error:
        return {"status": "hold", "reason": f"基础周期趋势分析失败：{error}"}

    base_direction = base_trend.get("direction")
    if base_direction not in {"bullish", "bearish", "neutral"}:
        return {"status": "hold", "reason": "基础周期趋势方向无效"}

    if base_direction == "neutral":
        return {
            "status": "hold",
            "reason": "基础周期趋势不明确",
            "base_direction": base_direction,
            "timeframes": {},
        }

    if current_time is None:
        import time
        now_ms = int(time.time() * 1000)
    else:
        if (
            isinstance(current_time, bool)
            or not isinstance(current_time, int)
            or current_time < 0
        ):
            return {"status": "hold", "reason": "当前时间必须是非负毫秒整数"}
        now_ms = current_time

    reports = {}
    for interval, candles in sorted(
        timeframe_klines.items(),
        key=lambda item: _interval_ms(item[0]) or 0,
    ):
        higher_ms = _interval_ms(interval)
        if (
            not isinstance(interval, str)
            or higher_ms is None
            or higher_ms <= base_ms
        ):
            return {
                "status": "hold",
                "reason": f"确认周期{interval!r}不是受支持的更高周期",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        if not isinstance(candles, list) or not candles:
            return {
                "status": "hold",
                "reason": f"{interval}高周期K线缺失",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        try:
            check = KlineIntegrityChecker(interval).check(
                candles, current_time=current_time,
            )
        except (TypeError, ValueError, OverflowError) as error:
            return {
                "status": "hold",
                "reason": f"{interval}高周期完整性检查失败：{error}",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        if not check.get("valid"):
            return {
                "status": "hold",
                "reason": f"{interval}高周期K线不完整",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        close_time = candles[-1].get("close_time")
        if (
            isinstance(close_time, bool)
            or not isinstance(close_time, int)
            or close_time < 0
            or close_time > base_close_time
        ):
            return {
                "status": "hold",
                "reason": f"{interval}高周期数据晚于基础周期，存在时间错位",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        if now_ms - close_time > higher_ms * max_staleness_intervals:
            return {
                "status": "hold",
                "reason": f"{interval}高周期数据已过期",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        try:
            trend = analyze_trend(
                [item["close"] for item in candles],
                short_period=short_period,
                long_period=long_period,
            )
        except (ArithmeticError, KeyError, TypeError, ValueError) as error:
            return {
                "status": "hold",
                "reason": f"{interval}趋势分析失败：{error}",
                "base_direction": base_direction,
                "timeframes": reports,
            }

        direction = trend.get("direction")
        reports[interval] = {
            "direction": direction,
            "close_time": close_time,
            "short_ma": trend.get("short_ma"),
            "long_ma": trend.get("long_ma"),
        }
        if direction != base_direction:
            return {
                "status": "hold",
                "reason": f"{interval}周期方向与基础周期冲突或不明确",
                "base_direction": base_direction,
                "timeframes": reports,
            }

    return {
        "status": "success",
        "direction": base_direction,
        "base_direction": base_direction,
        "timeframes": reports,
        "reason": "所有确认周期方向一致且数据时间有效",
    }
