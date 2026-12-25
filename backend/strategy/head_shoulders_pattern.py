"""Research-only head-and-shoulders reversal detector.

Pivots are only accepted after their right-hand confirmation bars have closed.
The final candle is reserved for neckline-breakout confirmation and never
participates in pivot selection.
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


def _pivots(candles, radius, field, mode):
    values = [float(c[field]) for c in candles]
    found = []
    for index in range(radius, len(values) - radius):
        left = values[index-radius:index]
        right = values[index+1:index+radius+1]
        value = values[index]
        if mode == "high" and value > max(left) and value >= max(right):
            found.append((index, value))
        elif mode == "low" and value < min(left) and value <= min(right):
            found.append((index, value))
    return found


def _line_at(first, second, x):
    (x1, y1), (x2, y2) = first, second
    if x2 <= x1:
        return None
    return y1 + (y2-y1) * (x-x1) / (x2-x1)


def _result(status, pattern, direction, signal, reason, **metrics):
    return {
        "status": status, "pattern": pattern, "direction": direction,
        "signal": signal, "reason": reason, **metrics,
        "lookahead_safe": True, "executable_signal": False,
    }


def analyze_head_shoulders_breakout(
    klines, *, window_bars=40, atr_period=14, pivot_radius=2,
    shoulder_tolerance_atr=0.75, min_head_height_atr=1.0,
    breakout_buffer_atr=0.10, min_breakout_volume_ratio=1.20,
):
    """Detect standard/inverse H&S with confirmed pivots and close breakout."""
    for name, value in (("window_bars", window_bars), ("atr_period", atr_period),
                        ("pivot_radius", pivot_radius)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be an integer >= 1")
    for name, value in (("shoulder_tolerance_atr", shoulder_tolerance_atr),
                        ("min_head_height_atr", min_head_height_atr),
                        ("breakout_buffer_atr", breakout_buffer_atr),
                        ("min_breakout_volume_ratio", min_breakout_volume_ratio)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if window_bars < pivot_radius * 2 + 5 or min_breakout_volume_ratio > 100:
        raise ValueError("head-and-shoulders thresholds are outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    if len(klines) < max(window_bars, atr_period + 1) + 1:
        return _result("warmup", None, None, "none", "insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    history = klines[:-1]
    window = history[-window_bars:]
    offset = len(history) - len(window)
    atr = _atr(history, atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return _result("warmup", None, None, "none", "ATR baseline unavailable")

    highs = _pivots(window, pivot_radius, "high", "high")
    lows = _pivots(window, pivot_radius, "low", "low")
    candidates = []
    tolerance = shoulder_tolerance_atr * atr
    prominence = min_head_height_atr * atr

    for mode, pivots, opposite, pattern, direction, signal, comparator in (
        ("top", highs, lows, "head_and_shoulders_top", "bearish", "bearish_breakdown", 1),
        ("bottom", lows, highs, "inverse_head_and_shoulders", "bullish", "bullish_breakout", -1),
    ):
        for i in range(len(pivots) - 2):
            left, head, right = pivots[i:i+3]
            if not (left[0] < head[0] < right[0]):
                continue
            if mode == "top":
                valid_shape = head[1] - max(left[1], right[1]) >= prominence and abs(left[1]-right[1]) <= tolerance
                between_left = [p for p in opposite if left[0] < p[0] < head[0]]
                between_right = [p for p in opposite if head[0] < p[0] < right[0]]
                neckline_points = (
                    min(between_left, key=lambda p:p[1]) if between_left else None,
                    min(between_right, key=lambda p:p[1]) if between_right else None,
                )
            else:
                valid_shape = min(left[1], right[1]) - head[1] >= prominence and abs(left[1]-right[1]) <= tolerance
                between_left = [p for p in opposite if left[0] < p[0] < head[0]]
                between_right = [p for p in opposite if head[0] < p[0] < right[0]]
                neckline_points = (
                    max(between_left, key=lambda p:p[1]) if between_left else None,
                    max(between_right, key=lambda p:p[1]) if between_right else None,
                )
            if valid_shape and all(neckline_points):
                candidates.append((right[0], mode, pattern, direction, signal, neckline_points, left, head, right))

    if not candidates:
        return _result("warmup", None, None, "none", "no confirmed three-pivot shoulder/head structure")
    _, mode, pattern, direction, signal, neckline_points, left, head, right = max(candidates, key=lambda item:item[0])
    # Convert window-local pivot indices to history-local indices for audit.
    neck_a = (neckline_points[0][0] + offset, neckline_points[0][1])
    neck_b = (neckline_points[1][0] + offset, neckline_points[1][1])
    breakout_index = len(history)
    neckline = _line_at(neck_a, neck_b, breakout_index)
    if neckline is None:
        return _result("warmup", None, None, "none", "neckline geometry is invalid")
    buffer = breakout_buffer_atr * atr
    close = float(klines[-1]["close"])
    crossed = close < neckline - buffer if mode == "top" else close > neckline + buffer
    common = {
        "atr": atr, "neckline": neckline,
        "left_shoulder": left[1], "head": head[1], "right_shoulder": right[1],
        "neckline_points": [list(neck_a), list(neck_b)],
        "structure_id": f"hs:{pattern}:{offset+left[0]}:{offset+right[0]}:{len(klines)-1}",
    }
    if not crossed:
        return _result("forming", pattern, direction, "none",
                       "confirmed pivot structure has not closed beyond neckline", **common)
    baseline = median(float(c["volume"]) for c in window)
    ratio = float(klines[-1]["volume"]) / baseline if baseline > 0 else None
    common["volume_ratio"] = ratio
    if ratio is None or not math.isfinite(ratio) or ratio < min_breakout_volume_ratio:
        return _result("unconfirmed", pattern, direction, "none",
                       "neckline close lacks relative volume confirmation", **common)
    return _result("confirmed", pattern, direction, signal,
                   "three confirmed pivots, neckline close and relative volume confirmed", **common)
