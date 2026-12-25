"""Research-only horizontal trading-range (box) detector.

The final closed candle is evaluated for a close-confirmed boundary break.
The detector emits advisory research metadata only and never places orders.
"""
from __future__ import annotations

import math
from statistics import median

from backend.market_data.data_validator import validate_kline


def _atr(candles, period):
    ranges = []
    for index, candle in enumerate(candles):
        high, low = float(candle["high"]), float(candle["low"])
        previous = float(candles[index - 1]["close"]) if index else float(candle["close"])
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    return math.fsum(ranges[-period:]) / period


def _result(status, signal, reason, **metrics):
    return {
        "status": status,
        "pattern": "horizontal_box",
        "signal": signal,
        "reason": reason,
        **metrics,
        "lookahead_safe": True,
        "executable_signal": False,
    }


def analyze_box_breakout(
    klines,
    *,
    window_bars=20,
    atr_period=14,
    max_range_atr=4.0,
    boundary_tolerance_atr=0.20,
    min_boundary_touches=2,
    breakout_buffer_atr=0.10,
    min_breakout_volume_ratio=1.20,
):
    """Identify a horizontal range and evaluate only the final close for breakout."""
    for name, value in (("window_bars", window_bars), ("atr_period", atr_period),
                        ("min_boundary_touches", min_boundary_touches)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 2:
            raise ValueError(f"{name} must be an integer >= 2")
    for name, value in (("max_range_atr", max_range_atr),
                        ("boundary_tolerance_atr", boundary_tolerance_atr),
                        ("breakout_buffer_atr", breakout_buffer_atr),
                        ("min_breakout_volume_ratio", min_breakout_volume_ratio)):
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f"{name} must be finite and positive")
    if min_boundary_touches > window_bars or min_breakout_volume_ratio > 100:
        raise ValueError("box thresholds are outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    required = max(window_bars, atr_period + 1) + 1
    if len(klines) < required:
        return _result("warmup", "none", "insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    history = klines[:-1]
    window = history[-window_bars:]
    breakout = klines[-1]
    atr = _atr(history, atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return _result("warmup", "none", "ATR baseline unavailable")

    upper = max(float(c["high"]) for c in window)
    lower = min(float(c["low"]) for c in window)
    width = upper - lower
    width_atr = width / atr
    if width <= 0 or width_atr > max_range_atr:
        return _result("warmup", "none", "range is too wide or invalid",
                       atr=atr, upper_boundary=upper, lower_boundary=lower,
                       range_width_atr=width_atr)

    tolerance = boundary_tolerance_atr * atr
    upper_touches = sum(1 for c in window if upper - float(c["high"]) <= tolerance)
    lower_touches = sum(1 for c in window if float(c["low"]) - lower <= tolerance)
    common = {
        "upper_boundary": upper,
        "lower_boundary": lower,
        "atr": atr,
        "range_width_atr": width_atr,
        "upper_touches": upper_touches,
        "lower_touches": lower_touches,
        "structure_id": f"box:{len(klines) - window_bars - 1}:{len(klines) - 1}",
    }
    if upper_touches < min_boundary_touches or lower_touches < min_boundary_touches:
        return _result("warmup", "none", "insufficient independent boundary touches", **common)

    close = float(breakout["close"])
    buffer = breakout_buffer_atr * atr
    if close > upper + buffer:
        direction, signal = "bullish", "bullish_breakout"
        invalidation, level = lower, upper
    elif close < lower - buffer:
        direction, signal = "bearish", "bearish_breakout"
        invalidation, level = upper, lower
    else:
        return _result("forming", "none", "horizontal range remains intact",
                       direction="neutral", **common)

    baseline = median(float(c["volume"]) for c in window)
    volume = float(breakout["volume"])
    ratio = volume / baseline if baseline > 0 else None
    common.update({
        "direction": direction,
        "breakout_level": level,
        "invalidation_level": invalidation,
        "volume_ratio": ratio,
    })
    if ratio is None or not math.isfinite(ratio) or ratio < min_breakout_volume_ratio:
        return _result("unconfirmed", "none", "close broke range but volume confirmation is insufficient", **common)
    return _result("confirmed", signal, "horizontal range close and relative volume confirmed", **common)
