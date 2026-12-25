"""Research-only bull/bear flag breakout detector.

The detector consumes closed OHLCV candles only. It identifies an impulse,
a compact counter-trend/sideways consolidation, and a close-confirmed breakout.
It never creates orders and never marks a signal as executable.
"""
from __future__ import annotations

import math

from backend.market_data.data_validator import validate_kline


def _atr(klines, period):
    ranges = []
    for index, candle in enumerate(klines):
        high = float(candle["high"])
        low = float(candle["low"])
        previous = float(klines[index - 1]["close"]) if index else float(candle["close"])
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    return math.fsum(ranges[-period:]) / period


def _slope(values):
    count = len(values)
    x_mean = (count - 1) / 2
    y_mean = math.fsum(values) / count
    denominator = math.fsum((i - x_mean) ** 2 for i in range(count))
    if denominator <= 0:
        return 0.0
    return math.fsum((i - x_mean) * (value - y_mean) for i, value in enumerate(values)) / denominator


def _warmup(reason):
    return {
        "status": "warmup",
        "pattern": None,
        "signal": "none",
        "reason": reason,
        "lookahead_safe": True,
        "executable_signal": False,
    }


def analyze_flag_breakout(
    klines,
    *,
    pole_bars=12,
    flag_bars=8,
    atr_period=14,
    min_pole_atr=3.0,
    max_flag_retracement=0.55,
    max_flag_range_atr=3.0,
    breakout_buffer_atr=0.10,
    min_breakout_volume_ratio=1.20,
):
    """Detect a confirmed bull/bear flag on the final closed candle.

    The impulse and consolidation windows end strictly before the final
    breakout candle. Volume is compared with the preceding flag-window mean.
    All thresholds are research parameters and require out-of-sample tuning.
    """
    for name, value in (
        ("pole_bars", pole_bars), ("flag_bars", flag_bars), ("atr_period", atr_period)
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 2:
            raise ValueError(f"{name} must be an integer >= 2")
    for name, value in (
        ("min_pole_atr", min_pole_atr),
        ("max_flag_retracement", max_flag_retracement),
        ("max_flag_range_atr", max_flag_range_atr),
        ("breakout_buffer_atr", breakout_buffer_atr),
        ("min_breakout_volume_ratio", min_breakout_volume_ratio),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if max_flag_retracement >= 1 or min_breakout_volume_ratio > 100:
        raise ValueError("flag thresholds are outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    required = pole_bars + flag_bars + atr_period + 1
    if len(klines) < required:
        return _warmup("insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    atr = _atr(klines[:-1], atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return _warmup("ATR baseline unavailable")

    breakout = klines[-1]
    flag = klines[-(flag_bars + 1):-1]
    pole = klines[-(flag_bars + pole_bars + 1):-(flag_bars + 1)]
    pole_start = float(pole[0]["open"])
    pole_end = float(pole[-1]["close"])
    impulse = pole_end - pole_start
    pole_atr = abs(impulse) / atr
    if pole_atr < min_pole_atr:
        return _warmup("preceding impulse is too weak for a flagpole")

    flag_high = max(float(c["high"]) for c in flag)
    flag_low = min(float(c["low"]) for c in flag)
    flag_range_atr = (flag_high - flag_low) / atr
    if flag_range_atr > max_flag_range_atr:
        return _warmup("consolidation range is too wide")

    flag_start = float(flag[0]["close"])
    flag_end = float(flag[-1]["close"])
    if impulse > 0:
        retracement = max(0.0, (pole_end - flag_low) / max(abs(impulse), atr * 1e-9))
        consolidation_slope = _slope([float(c["close"]) for c in flag])
        slope_ok = consolidation_slope <= atr * 0.08
        direction = "bullish"
        breakout_level = flag_high
        close = float(breakout["close"])
        triggered = close > breakout_level + breakout_buffer_atr * atr
        invalidation = flag_low
    else:
        retracement = max(0.0, (flag_high - pole_end) / max(abs(impulse), atr * 1e-9))
        consolidation_slope = _slope([float(c["close"]) for c in flag])
        slope_ok = consolidation_slope >= -atr * 0.08
        direction = "bearish"
        breakout_level = flag_low
        close = float(breakout["close"])
        triggered = close < breakout_level - breakout_buffer_atr * atr
        invalidation = flag_high

    if retracement > max_flag_retracement:
        return _warmup("consolidation retracement is too deep")
    if not slope_ok:
        return _warmup("consolidation is not sufficiently counter-trend or sideways")

    baseline_volume = math.fsum(float(c["volume"]) for c in flag) / flag_bars
    breakout_volume = float(breakout["volume"])
    volume_ratio = breakout_volume / baseline_volume if baseline_volume > 0 else None
    if volume_ratio is None or not math.isfinite(volume_ratio):
        return _warmup("flag volume baseline unavailable")
    if not triggered:
        return {
            "status": "forming",
            "pattern": "bull_flag" if direction == "bullish" else "bear_flag",
            "direction": direction,
            "signal": "none",
            "reason": "flag structure detected; final candle has not closed beyond breakout boundary",
            "breakout_level": breakout_level,
            "invalidation_level": invalidation,
            "pole_atr": pole_atr,
            "retracement_ratio": retracement,
            "flag_range_atr": flag_range_atr,
            "volume_ratio": volume_ratio,
            "lookahead_safe": True,
            "executable_signal": False,
        }
    if volume_ratio < min_breakout_volume_ratio:
        return {
            "status": "unconfirmed",
            "pattern": "bull_flag" if direction == "bullish" else "bear_flag",
            "direction": direction,
            "signal": "none",
            "reason": "breakout close lacks required relative volume confirmation",
            "breakout_level": breakout_level,
            "invalidation_level": invalidation,
            "pole_atr": pole_atr,
            "retracement_ratio": retracement,
            "flag_range_atr": flag_range_atr,
            "volume_ratio": volume_ratio,
            "lookahead_safe": True,
            "executable_signal": False,
        }

    return {
        "status": "confirmed",
        "pattern": "bull_flag" if direction == "bullish" else "bear_flag",
        "direction": direction,
        "signal": "bullish_breakout" if direction == "bullish" else "bearish_breakout",
        "reason": "impulse, compact flag consolidation, close breakout and relative volume confirmed",
        "breakout_level": breakout_level,
        "invalidation_level": invalidation,
        "atr": atr,
        "pole_atr": pole_atr,
        "retracement_ratio": retracement,
        "flag_range_atr": flag_range_atr,
        "volume_ratio": volume_ratio,
        "structure_id": f"flag:{direction}:{len(klines) - flag_bars - 1}:{len(klines) - 1}",
        "lookahead_safe": True,
        "executable_signal": False,
    }
