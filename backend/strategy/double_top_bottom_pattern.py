"""Research-only double-top and double-bottom detector.

Uses right-confirmed pivots in a fixed pre-breakout window. The final candle
is reserved for neckline-breakout and relative-volume confirmation.
"""
from __future__ import annotations

import math
from statistics import median

from backend.market_data.data_validator import validate_kline


def _atr(candles, period):
    ranges = []
    for index, candle in enumerate(candles):
        high, low = float(candle["high"]), float(candle["low"])
        previous = float(candles[index-1]["close"]) if index else float(candle["close"])
        ranges.append(max(high-low, abs(high-previous), abs(low-previous)))
    return math.fsum(ranges[-period:]) / period


def _pivots(candles, radius, field, mode):
    values = [float(c[field]) for c in candles]
    result = []
    for i in range(radius, len(values)-radius):
        value = values[i]
        left, right = values[i-radius:i], values[i+1:i+radius+1]
        if mode == "high" and value > max(left) and value >= max(right):
            result.append((i, value))
        elif mode == "low" and value < min(left) and value <= min(right):
            result.append((i, value))
    return result


def _result(status, pattern, direction, signal, reason, **metrics):
    return {
        "status": status, "pattern": pattern, "direction": direction,
        "signal": signal, "reason": reason, **metrics,
        "lookahead_safe": True, "executable_signal": False,
    }


def analyze_double_top_bottom(
    klines, *, window_bars=40, atr_period=14, pivot_radius=2,
    level_tolerance_atr=0.75, min_separation_bars=4,
    min_reversal_depth_atr=1.0, breakout_buffer_atr=0.10,
    min_breakout_volume_ratio=1.20,
):
    """Detect double tops/bottoms and confirm only a close beyond the neckline."""
    for name, value in (("window_bars", window_bars), ("atr_period", atr_period),
                        ("pivot_radius", pivot_radius), ("min_separation_bars", min_separation_bars)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be an integer >= 1")
    for name, value in (("level_tolerance_atr", level_tolerance_atr),
                        ("min_reversal_depth_atr", min_reversal_depth_atr),
                        ("breakout_buffer_atr", breakout_buffer_atr),
                        ("min_breakout_volume_ratio", min_breakout_volume_ratio)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be finite and positive")
    if window_bars < pivot_radius*2+3 or min_breakout_volume_ratio > 100:
        raise ValueError("double-pattern thresholds are outside supported bounds")
    if not isinstance(klines, list):
        raise ValueError("klines must be a list")
    if len(klines) < max(window_bars, atr_period+1)+1:
        return _result("warmup", None, None, "none", "insufficient closed candles")
    for index, candle in enumerate(klines):
        if not validate_kline(candle):
            raise ValueError(f"invalid OHLCV at candle {index}")

    history = klines[:-1]
    window = history[-window_bars:]
    offset = len(history)-len(window)
    atr = _atr(history, atr_period)
    if not math.isfinite(atr) or atr <= 0:
        return _result("warmup", None, None, "none", "ATR baseline unavailable")
    tolerance = level_tolerance_atr*atr
    depth_required = min_reversal_depth_atr*atr
    candidates = []

    for mode, pivots, opposite, pattern, direction, signal in (
        ("top", _pivots(window,pivot_radius,"high","high"), _pivots(window,pivot_radius,"low","low"),
         "double_top","bearish","bearish_breakdown"),
        ("bottom", _pivots(window,pivot_radius,"low","low"), _pivots(window,pivot_radius,"high","high"),
         "double_bottom","bullish","bullish_breakout"),
    ):
        for i in range(len(pivots)-1):
            first, second = pivots[i:i+2]
            if second[0]-first[0] < min_separation_bars:
                continue
            between = [p for p in opposite if first[0] < p[0] < second[0]]
            if not between or abs(first[1]-second[1]) > tolerance:
                continue
            neckline_point = (min(between,key=lambda p:p[1]) if mode=="top"
                              else max(between,key=lambda p:p[1]))
            depth = ((min(first[1],second[1])-neckline_point[1]) if mode=="top"
                     else (neckline_point[1]-max(first[1],second[1])))
            if depth >= depth_required:
                candidates.append((second[0],mode,pattern,direction,signal,first,second,neckline_point,depth))

    if not candidates:
        return _result("warmup",None,None,"none","no confirmed double-pivot reversal structure")
    _,mode,pattern,direction,signal,first,second,neckline_point,depth=max(candidates,key=lambda item:item[0])
    neckline=neckline_point[1]
    close=float(klines[-1]["close"])
    buffer=breakout_buffer_atr*atr
    crossed=close < neckline-buffer if mode=="top" else close > neckline+buffer
    common={
        "atr":atr,"first_pivot":first[1],"second_pivot":second[1],
        "neckline":neckline,"reversal_depth_atr":depth/atr,
        "structure_id":f"double:{pattern}:{offset+first[0]}:{offset+second[0]}:{len(klines)-1}",
    }
    if not crossed:
        return _result("forming",pattern,direction,"none",
                       "double-pivot structure has not closed beyond neckline",**common)
    baseline=median(float(c["volume"]) for c in window)
    ratio=float(klines[-1]["volume"])/baseline if baseline>0 else None
    common["volume_ratio"]=ratio
    if ratio is None or not math.isfinite(ratio) or ratio<min_breakout_volume_ratio:
        return _result("unconfirmed",pattern,direction,"none",
                       "neckline close lacks relative volume confirmation",**common)
    return _result("confirmed",pattern,direction,signal,
                   "two confirmed pivots, reversal depth, neckline close and volume confirmed",**common)
