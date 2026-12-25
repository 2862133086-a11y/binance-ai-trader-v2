"""Price-channel research detector built only from confirmed swing points.

This module emits research labels only. It never creates orders.
"""
from __future__ import annotations

import math

from backend.market_data.data_validator import validate_kline
from backend.strategy.market_structure import find_swing_points


def _regression(points):
    xs = [float(point["index"]) for point in points]
    ys = [float(point["price"]) for point in points]
    x_mean = math.fsum(xs) / len(xs)
    y_mean = math.fsum(ys) / len(ys)
    denominator = math.fsum((x - x_mean) ** 2 for x in xs)
    if denominator <= 0:
        return None
    slope = math.fsum(
        (x - x_mean) * (y - y_mean) for x, y in zip(xs, ys)
    ) / denominator
    intercept = y_mean - slope * x_mean
    return slope, intercept


def _atr(klines, period):
    ranges = []
    for index, candle in enumerate(klines):
        high = float(candle["high"])
        low = float(candle["low"])
        previous_close = (
            float(klines[index - 1]["close"]) if index else float(candle["close"])
        )
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    sample = ranges[-period:]
    return math.fsum(sample) / len(sample)


def analyze_price_channel(
    klines,
    *,
    left=2,
    right=2,
    atr_period=14,
    min_touches_per_side=2,
    touch_tolerance_atr=0.35,
    parallel_slope_tolerance_atr=0.20,
    breakout_buffer_atr=0.15,
    flat_slope_atr=0.03,
):
    """Classify rising/falling/horizontal channels and confirmed boundary breaks.

    All K-lines supplied must be closed candles. A pivot is usable only when
    its right-side confirmation candle is strictly earlier than the final bar.
    """
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    for name, value in (
        ("left", left), ("right", right), ("atr_period", atr_period),
        ("min_touches_per_side", min_touches_per_side),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    if len(klines) < max(atr_period + 2, left + right + 5):
        return {
            "status": "warmup", "signal": "none",
            "reason": "insufficient candles", "lookahead_safe": True,
            "executable_signal": False,
        }
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")
    for name, value in (
        ("touch_tolerance_atr", touch_tolerance_atr),
        ("parallel_slope_tolerance_atr", parallel_slope_tolerance_atr),
        ("breakout_buffer_atr", breakout_buffer_atr),
        ("flat_slope_atr", flat_slope_atr),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{name} must be finite and nonnegative")

    last_index = len(klines) - 1
    pivots = find_swing_points(klines, left=left, right=right)
    highs = [p for p in pivots["swing_highs"] if p["confirmed_at"] < last_index]
    lows = [p for p in pivots["swing_lows"] if p["confirmed_at"] < last_index]
    if len(highs) < min_touches_per_side or len(lows) < min_touches_per_side:
        return {"status": "warmup", "signal": "none", "reason": "not enough confirmed pivots", "lookahead_safe": True, "executable_signal": False}

    upper = _regression(highs)
    lower = _regression(lows)
    if upper is None or lower is None:
        return {"status": "warmup", "signal": "none", "reason": "pivot regression unavailable", "lookahead_safe": True, "executable_signal": False}
    upper_slope, upper_intercept = upper
    lower_slope, lower_intercept = lower
    atr = _atr(klines, atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return {"status": "invalid", "signal": "none", "reason": "ATR unavailable", "lookahead_safe": True, "executable_signal": False}

    slope_gap = abs(upper_slope - lower_slope)
    if slope_gap > parallel_slope_tolerance_atr * atr:
        return {"status": "no_channel", "signal": "none", "reason": "channel boundaries are not parallel", "lookahead_safe": True, "executable_signal": False}

    upper_now = upper_slope * last_index + upper_intercept
    lower_now = lower_slope * last_index + lower_intercept
    if not all(math.isfinite(v) for v in (upper_now, lower_now)) or upper_now <= lower_now:
        return {"status": "no_channel", "signal": "none", "reason": "channel boundaries invalid or crossed", "lookahead_safe": True, "executable_signal": False}

    upper_touches = sum(
        abs(p["price"] - (upper_slope * p["index"] + upper_intercept)) <= touch_tolerance_atr * atr
        for p in highs
    )
    lower_touches = sum(
        abs(p["price"] - (lower_slope * p["index"] + lower_intercept)) <= touch_tolerance_atr * atr
        for p in lows
    )
    if upper_touches < min_touches_per_side or lower_touches < min_touches_per_side:
        return {"status": "forming", "signal": "none", "reason": "insufficient independent boundary touches", "lookahead_safe": True, "executable_signal": False}

    mean_slope = (upper_slope + lower_slope) / 2
    if abs(mean_slope) <= flat_slope_atr * atr:
        channel_type = "horizontal"
    elif mean_slope > 0:
        channel_type = "rising"
    else:
        channel_type = "falling"

    close = float(klines[-1]["close"])
    buffer = breakout_buffer_atr * atr
    if close > upper_now + buffer:
        signal = "upside_breakout"
    elif close < lower_now - buffer:
        signal = "downside_breakout"
    else:
        signal = "inside_channel"

    # A stable identity is tied to the pivot set used, not a future-redrawn line.
    pivot_key = (
        highs[-1]["index"], lows[-1]["index"],
        highs[0]["index"], lows[0]["index"],
    )
    return {
        "status": "confirmed",
        "channel_type": channel_type,
        "signal": signal,
        "upper_boundary": {"slope_per_bar": upper_slope, "intercept": upper_intercept, "value_now": upper_now},
        "lower_boundary": {"slope_per_bar": lower_slope, "intercept": lower_intercept, "value_now": lower_now},
        "atr": atr,
        "breakout_buffer": buffer,
        "touches": {"upper": upper_touches, "lower": lower_touches},
        "pivot_indices": {"highs": [p["index"] for p in highs], "lows": [p["index"] for p in lows]},
        "pivot_confirmed_at": {"highs": [p["confirmed_at"] for p in highs], "lows": [p["confirmed_at"] for p in lows]},
        "structure_id": "channel:" + ":".join(map(str, pivot_key)),
        "lookahead_safe": True,
        "executable_signal": False,
    }
