"""Closed-candle realized-volatility health metrics for V3.0.

Current 1h realized volatility is compared with the median of the 12
preceding, non-overlapping 1h realized-volatility windows.
"""
from __future__ import annotations

import math
import statistics

INTERVAL_MS = 15 * 60 * 1000
REQUIRED_CANDLES = 53  # 52 returns: 12h baseline plus current 1h


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _realized_volatility(returns):
    return math.sqrt(sum(value * value for value in returns))


def derive_v3_volatility_metrics(klines, *, now_ms):
    """Return current 1h RV divided by median prior-12h hourly RV.

    RV is the square root of summed squared 15m log returns, in percentage
    points. The baseline uses 12 consecutive, non-overlapping hourly windows.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(klines, (list, tuple)):
        return {"status": "incomplete", "metrics": None, "missing": ["15m_klines"]}

    parsed = []
    seen = set()
    for candle in klines:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "volatility_candle_format_invalid"}
        opened, closed, close = candle.get("open_time"), candle.get("close_time"), candle.get("close")
        if (
            isinstance(opened, bool) or not isinstance(opened, int)
            or isinstance(closed, bool) or not isinstance(closed, int)
            or opened <= 0 or opened % INTERVAL_MS
            or closed != opened + INTERVAL_MS - 1 or closed >= now_ms
            or opened in seen or not _finite_positive(close)
        ):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "volatility_timestamp_or_close_invalid"}
        seen.add(opened)
        parsed.append((opened, float(close)))

    parsed.sort(key=lambda item: item[0])
    if len(parsed) < REQUIRED_CANDLES:
        return {"status": "incomplete", "metrics": None,
                "missing": ["at_least_53_closed_15m_candles"]}
    selected = parsed[-REQUIRED_CANDLES:]
    if any(cur[0] - prev[0] != INTERVAL_MS for prev, cur in zip(selected, selected[1:])):
        return {"status": "incomplete", "metrics": None,
                "reason": "volatility_15m_history_gap"}

    expected_latest = (now_ms // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS
    if selected[-1][0] != expected_latest:
        return {"status": "incomplete", "metrics": None,
                "reason": "volatility_latest_15m_candle_stale"}

    closes = [item[1] for item in selected]
    returns = [
        math.log(closes[index] / closes[index - 1]) * 100.0
        for index in range(1, len(closes))
    ]
    if any(not math.isfinite(value) for value in returns):
        return {"status": "invalid_data", "metrics": None,
                "reason": "volatility_return_non_finite"}

    prior_hourly_vols = [
        _realized_volatility(returns[offset:offset + 4])
        for offset in range(0, 48, 4)
    ]
    baseline = statistics.median(prior_hourly_vols)
    current = _realized_volatility(returns[48:52])
    if not math.isfinite(baseline) or not math.isfinite(current) or baseline <= 0:
        return {"status": "incomplete", "metrics": None,
                "reason": "volatility_baseline_zero_or_invalid"}

    ratio = current / baseline
    if not math.isfinite(ratio):
        return {"status": "invalid_data", "metrics": None,
                "reason": "volatility_ratio_non_finite"}

    return {
        "status": "success",
        "metrics": {"volatility_ratio": ratio},
        "current_1h_realized_volatility_percent": current,
        "prior_12h_hourly_realized_volatility_percent": prior_hourly_vols,
        "prior_12h_median_hourly_realized_volatility_percent": baseline,
        "baseline_window_count": 12,
        "baseline_window": "12_preceding_non_overlapping_1h_windows",
        "current_window": "latest_closed_1h_from_four_15m_returns",
        "interval": "15m",
        "observation_count": REQUIRED_CANDLES,
        "latest_close_time_ms": selected[-1][0] + INTERVAL_MS - 1,
        "closed_candles_only": True,
    }
