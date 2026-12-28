"""Validated closed-candle price, relative-strength and breakout metrics for V3.

Pure calculations only: callers provide synchronized Binance public OHLCV data.
"""
from __future__ import annotations

import math

INTERVAL_MS = 15 * 60 * 1000


def _finite(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _validated_closes(candles, *, now_ms, minimum, name):
    if not isinstance(candles, (list, tuple)) or len(candles) < minimum:
        return None, {"status": "incomplete", "metrics": None,
                      "missing": [f"{name}_at_least_{minimum}_closed_15m_candles"]}
    parsed = []
    seen = set()
    for candle in candles:
        if not isinstance(candle, dict):
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": f"{name}_candle_format_invalid"}
        opened, closed, close = candle.get("open_time"), candle.get("close_time"), candle.get("close")
        if (isinstance(opened, bool) or not isinstance(opened, int)
                or isinstance(closed, bool) or not isinstance(closed, int)
                or opened <= 0 or opened % INTERVAL_MS
                or closed != opened + INTERVAL_MS - 1 or closed >= now_ms
                or opened in seen or not _finite(close) or float(close) <= 0):
            return None, {"status": "invalid_data", "metrics": None,
                          "reason": f"{name}_timestamp_or_close_invalid"}
        seen.add(opened)
        parsed.append((opened, float(close)))
    parsed.sort(key=lambda row: row[0])
    if any(cur[0] - prev[0] != INTERVAL_MS for prev, cur in zip(parsed, parsed[1:])):
        return None, {"status": "incomplete", "metrics": None,
                      "reason": f"{name}_15m_history_gap"}
    expected_latest = (now_ms // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS
    if parsed[-1][0] != expected_latest:
        return None, {"status": "incomplete", "metrics": None,
                      "reason": f"{name}_latest_closed_candle_stale"}
    return parsed, None


def derive_v3_price_metrics(target_klines, btc_klines, eth_klines, *, now_ms):
    """Return 1h price move, BTC/ETH relative strength and 20-bar close breakout.

    Relative strength is target 1h percentage return minus benchmark 1h return.
    Breakout compares the latest closed candle close with the prior 20 candle
    high/low. An intrabar wick alone cannot confirm a breakout.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    target, error = _validated_closes(target_klines, now_ms=now_ms, minimum=21, name="target")
    if error:
        return error
    btc, error = _validated_closes(btc_klines, now_ms=now_ms, minimum=5, name="btc")
    if error:
        return error
    eth, error = _validated_closes(eth_klines, now_ms=now_ms, minimum=5, name="eth")
    if error:
        return error

    target_by_time = {row[0]: row[1] for row in target}
    btc_by_time = {row[0]: row[1] for row in btc}
    eth_by_time = {row[0]: row[1] for row in eth}
    target_times = [row[0] for row in target[-5:]]
    if any(t not in btc_by_time or t not in eth_by_time for t in target_times):
        return {"status": "incomplete", "metrics": None,
                "reason": "benchmark_klines_not_time_aligned"}
    if any(t not in target_by_time for t in target_times):
        return {"status": "incomplete", "metrics": None,
                "reason": "target_klines_not_time_aligned"}

    def pct(first, last):
        return (last / first - 1.0) * 100.0

    target_1h = pct(target[-5][1], target[-1][1])
    btc_1h = pct(btc_by_time[target_times[0]], btc_by_time[target_times[-1]])
    eth_1h = pct(eth_by_time[target_times[0]], eth_by_time[target_times[-1]])
    target_four_bar = pct(target[-5][1], target[-1][1])

    prior = target_klines
    # Validate highs/lows for the previous 20 candles and use close-only confirmation.
    by_open = {c["open_time"]: c for c in prior if isinstance(c, dict)}
    latest_open = target[-1][0]
    prior_opens = [latest_open - i * INTERVAL_MS for i in range(20, 0, -1)]
    if any(t not in by_open for t in prior_opens + [latest_open]):
        return {"status": "incomplete", "metrics": None,
                "reason": "breakout_20_bar_history_missing"}
    highs, lows = [], []
    for timestamp in prior_opens:
        candle = by_open[timestamp]
        high, low = candle.get("high"), candle.get("low")
        if not _finite(high) or not _finite(low) or float(high) < float(low) or float(low) <= 0:
            return {"status": "invalid_data", "metrics": None,
                    "reason": "breakout_high_low_invalid"}
        highs.append(float(high))
        lows.append(float(low))
    latest = by_open[latest_open]
    latest_close = float(latest["close"])
    prior_high, prior_low = max(highs), min(lows)
    if latest_close > prior_high:
        confirmed = True
        breakout_pct = (latest_close / prior_high - 1.0) * 100.0
        direction = "up"
    elif latest_close < prior_low:
        confirmed = True
        breakout_pct = (prior_low / latest_close - 1.0) * 100.0
        direction = "down"
    else:
        confirmed = False
        breakout_pct = 0.0
        direction = "neutral"

    metrics = {
        "price_change_1h_percent": target_1h,
        "price_change_4x15m_percent": target_four_bar,
        "relative_strength_vs_btc_percent": target_1h - btc_1h,
        "relative_strength_vs_eth_percent": target_1h - eth_1h,
        "breakout_confirmed": confirmed,
        "breakout_percent": breakout_pct,
        "breakout_direction": direction,
        "target_1h_return_percent": target_1h,
        "btc_1h_return_percent": btc_1h,
        "eth_1h_return_percent": eth_1h,
    }
    if any(not math.isfinite(v) for v in metrics.values() if isinstance(v, float)):
        return {"status": "invalid_data", "metrics": None,
                "reason": "derived_price_metric_non_finite"}
    return {"status": "success", "metrics": metrics,
            "interval": "15m", "closed_candles_only": True,
            "target_observation_count": len(target),
            "benchmark_observation_count": 5,
            "latest_close_time_ms": target[-1][0] + INTERVAL_MS - 1}
