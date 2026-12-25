"""Research-only rising/falling wedge detector.

Fits converging, same-direction boundaries on a fixed pre-breakout window.
The final closed candle is used only for breakout and volume confirmation.
"""
from __future__ import annotations

import math
from statistics import median

from backend.market_data.data_validator import validate_kline


def _slope(values):
    count = len(values)
    x_mean = (count - 1) / 2
    y_mean = math.fsum(values) / count
    denominator = math.fsum((i - x_mean) ** 2 for i in range(count))
    if denominator <= 0:
        return 0.0
    return math.fsum((i - x_mean) * (value - y_mean) for i, value in enumerate(values)) / denominator


def _line_at(values, slope, x):
    return math.fsum(values) / len(values) + slope * (x - (len(values) - 1) / 2)


def _atr(candles, period):
    ranges = []
    for index, candle in enumerate(candles):
        high, low = float(candle["high"]), float(candle["low"])
        previous = float(candles[index - 1]["close"]) if index else float(candle["close"])
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    return math.fsum(ranges[-period:]) / period


def _result(status, pattern, direction, signal, reason, **metrics):
    return {
        "status": status,
        "pattern": pattern,
        "direction": direction,
        "signal": signal,
        "reason": reason,
        **metrics,
        "lookahead_safe": True,
        "executable_signal": False,
    }


def analyze_wedge_breakout(
    klines,
    *,
    window_bars=20,
    atr_period=14,
    min_contraction=0.15,
    max_boundary_slope_atr=0.20,
    min_slope_atr=0.01,
    breakout_buffer_atr=0.10,
    min_breakout_volume_ratio=1.20,
):
    """Detect rising/falling wedges; output remains advisory research metadata."""
    for name, value in (("window_bars", window_bars), ("atr_period", atr_period)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 4:
            raise ValueError(f"{name} must be an integer >= 4")
    for name, value in (
        ("min_contraction", min_contraction),
        ("max_boundary_slope_atr", max_boundary_slope_atr),
        ("min_slope_atr", min_slope_atr),
        ("breakout_buffer_atr", breakout_buffer_atr),
        ("min_breakout_volume_ratio", min_breakout_volume_ratio),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if min_contraction >= 1 or min_slope_atr >= max_boundary_slope_atr or min_breakout_volume_ratio > 100:
        raise ValueError("wedge thresholds are outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    if len(klines) < max(window_bars, atr_period + 1) + 1:
        return _result("warmup", None, None, "none", "insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    history = klines[:-1]
    window = history[-window_bars:]
    breakout = klines[-1]
    atr = _atr(history, atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return _result("warmup", None, None, "none", "ATR baseline unavailable")

    highs = [float(c["high"]) for c in window]
    lows = [float(c["low"]) for c in window]
    upper_slope, lower_slope = _slope(highs), _slope(lows)
    start_width = highs[0] - lows[0]
    upper_now = _line_at(highs, upper_slope, window_bars)
    lower_now = _line_at(lows, lower_slope, window_bars)
    current_width = upper_now - lower_now
    if start_width <= 0 or current_width <= 0:
        return _result("warmup", None, None, "none", "invalid wedge boundary width")

    contraction = (start_width - current_width) / start_width
    upper_norm, lower_norm = upper_slope / atr, lower_slope / atr
    same_direction = upper_slope * lower_slope > 0
    converging = upper_slope < lower_slope
    if (
        not same_direction
        or not converging
        or contraction < min_contraction
        or min(abs(upper_norm), abs(lower_norm)) < min_slope_atr
        or max(abs(upper_norm), abs(lower_norm)) > max_boundary_slope_atr
    ):
        return _result(
            "warmup", None, None, "none",
            "boundaries are not a sufficiently convergent same-direction wedge",
            atr=atr, contraction_ratio=contraction,
            upper_slope_atr=upper_norm, lower_slope_atr=lower_norm,
        )

    pattern = "rising_wedge" if upper_slope > 0 else "falling_wedge"
    close = float(breakout["close"])
    buffer = breakout_buffer_atr * atr
    if close > upper_now + buffer:
        direction, signal, level, invalidation = "bullish", "bullish_breakout", upper_now, lower_now
    elif close < lower_now - buffer:
        direction, signal, level, invalidation = "bearish", "bearish_breakdown", lower_now, upper_now
    else:
        return _result(
            "forming", pattern, None, "none",
            "wedge geometry detected; final close has not cleared either boundary",
            atr=atr, contraction_ratio=contraction,
            upper_boundary=upper_now, lower_boundary=lower_now,
            upper_slope_atr=upper_norm, lower_slope_atr=lower_norm,
        )

    baseline = median(float(c["volume"]) for c in window)
    volume = float(breakout["volume"])
    ratio = volume / baseline if baseline > 0 else None
    common = {
        "atr": atr, "contraction_ratio": contraction,
        "upper_boundary": upper_now, "lower_boundary": lower_now,
        "upper_slope_atr": upper_norm, "lower_slope_atr": lower_norm,
        "breakout_level": level, "invalidation_level": invalidation,
        "volume_ratio": ratio,
        "structure_id": f"wedge:{pattern}:{len(klines)-window_bars-1}:{len(klines)-1}",
    }
    if ratio is None or not math.isfinite(ratio) or ratio < min_breakout_volume_ratio:
        return _result("unconfirmed", pattern, direction, "none",
                       "boundary close detected but relative volume confirmation is insufficient", **common)
    return _result("confirmed", pattern, direction, signal,
                   "convergent wedge, boundary close and relative volume confirmed", **common)
