"""Research-only triangle pattern and close-confirmed breakout detector.

Uses a fixed pre-breakout window and linear boundary fits. It never places
orders; all emitted candidates remain non-executable research evidence.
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
    return math.fsum(
        (i - x_mean) * (value - y_mean) for i, value in enumerate(values)
    ) / denominator


def _line_at(values, slope, x):
    intercept = math.fsum(values) / len(values) - slope * (len(values) - 1) / 2
    return intercept + slope * x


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


def analyze_triangle_breakout(
    klines,
    *,
    window_bars=20,
    atr_period=14,
    min_contraction=0.20,
    max_boundary_slope_atr=0.15,
    flat_slope_atr=0.025,
    breakout_buffer_atr=0.10,
    min_breakout_volume_ratio=1.20,
):
    """Classify symmetrical/ascending/descending triangles and confirm breakouts.

    The final candle is the sole breakout candle. Boundary fits use only the
    immediately preceding closed candles; thresholds are research defaults.
    """
    for name, value in (("window_bars", window_bars), ("atr_period", atr_period)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 3:
            raise ValueError(f"{name} must be an integer >= 3")
    for name, value in (
        ("min_contraction", min_contraction),
        ("max_boundary_slope_atr", max_boundary_slope_atr),
        ("flat_slope_atr", flat_slope_atr),
        ("breakout_buffer_atr", breakout_buffer_atr),
        ("min_breakout_volume_ratio", min_breakout_volume_ratio),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value <= 0
        ):
            raise ValueError(f"{name} must be finite and positive")
    if min_contraction >= 1 or flat_slope_atr >= max_boundary_slope_atr:
        raise ValueError("triangle thresholds are outside supported bounds")
    if min_breakout_volume_ratio > 100:
        raise ValueError("min_breakout_volume_ratio is outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")

    required = max(window_bars, atr_period + 1) + 1
    if len(klines) < required:
        return _result("warmup", None, None, "none", "insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    window = klines[-(window_bars + 1):-1]
    breakout = klines[-1]
    ranges = []
    history = klines[: -1]
    for index, candle in enumerate(history):
        high = float(candle["high"])
        low = float(candle["low"])
        previous = float(history[index - 1]["close"]) if index else float(candle["close"])
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    atr = math.fsum(ranges[-atr_period:]) / atr_period
    if not math.isfinite(atr) or atr <= 0:
        return _result("warmup", None, None, "none", "ATR baseline unavailable")

    highs = [float(candle["high"]) for candle in window]
    lows = [float(candle["low"]) for candle in window]
    upper_slope = _slope(highs)
    lower_slope = _slope(lows)
    start_width = highs[0] - lows[0]
    upper_now = _line_at(highs, upper_slope, window_bars)
    lower_now = _line_at(lows, lower_slope, window_bars)
    current_width = upper_now - lower_now
    if start_width <= 0 or current_width <= 0:
        return _result("warmup", None, None, "none", "invalid triangle boundary width")

    contraction = (start_width - current_width) / start_width
    upper_norm = upper_slope / atr
    lower_norm = lower_slope / atr
    if (
        contraction < min_contraction
        or upper_slope <= lower_slope
        or abs(upper_norm) > max_boundary_slope_atr
        or abs(lower_norm) > max_boundary_slope_atr
    ):
        return _result(
            "warmup", None, None, "none", "boundaries do not form a sufficiently convergent triangle",
            atr=atr, contraction_ratio=contraction,
            upper_slope_atr=upper_norm, lower_slope_atr=lower_norm,
        )

    upper_flat = abs(upper_norm) <= flat_slope_atr
    lower_flat = abs(lower_norm) <= flat_slope_atr
    if upper_flat and lower_norm > flat_slope_atr:
        pattern = "ascending_triangle"
    elif lower_flat and upper_norm < -flat_slope_atr:
        pattern = "descending_triangle"
    elif upper_norm < -flat_slope_atr and lower_norm > flat_slope_atr:
        pattern = "symmetrical_triangle"
    else:
        return _result(
            "forming", "converging_triangle", None, "none",
            "converging boundaries detected but subtype geometry is inconclusive",
            atr=atr, contraction_ratio=contraction,
            upper_boundary=upper_now, lower_boundary=lower_now,
            upper_slope_atr=upper_norm, lower_slope_atr=lower_norm,
        )

    close = float(breakout["close"])
    buffer = breakout_buffer_atr * atr
    if close > upper_now + buffer:
        direction, signal = "bullish", "bullish_breakout"
        invalidation = lower_now
        boundary = upper_now
    elif close < lower_now - buffer:
        direction, signal = "bearish", "bearish_breakout"
        invalidation = upper_now
        boundary = lower_now
    else:
        return _result(
            "forming", pattern, None, "none",
            "triangle geometry detected; final close has not cleared either boundary",
            atr=atr, contraction_ratio=contraction,
            upper_boundary=upper_now, lower_boundary=lower_now,
            upper_slope_atr=upper_norm, lower_slope_atr=lower_norm,
        )

    baseline_volume = median(float(candle["volume"]) for candle in window)
    volume = float(breakout["volume"])
    volume_ratio = volume / baseline_volume if baseline_volume > 0 else None
    common = {
        "atr": atr,
        "contraction_ratio": contraction,
        "upper_boundary": upper_now,
        "lower_boundary": lower_now,
        "breakout_level": boundary,
        "invalidation_level": invalidation,
        "upper_slope_atr": upper_norm,
        "lower_slope_atr": lower_norm,
        "volume_ratio": volume_ratio,
        "structure_id": f"triangle:{pattern}:{len(klines) - window_bars - 1}:{len(klines) - 1}",
    }
    if volume_ratio is None or not math.isfinite(volume_ratio) or volume_ratio < min_breakout_volume_ratio:
        return _result(
            "unconfirmed", pattern, direction, "none",
            "boundary close detected but relative volume confirmation is insufficient",
            **common,
        )
    return _result(
        "confirmed", pattern, direction, signal,
        "converging triangle, boundary close and relative volume confirmed",
        **common,
    )
