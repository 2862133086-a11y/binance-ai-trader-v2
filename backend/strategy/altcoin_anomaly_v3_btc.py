"""Validated BTC 1h environment direction for the isolated V3 scorer."""
from __future__ import annotations

import math

HOUR_MS = 60 * 60 * 1000
REQUIRED_CANDLES = 4
DIRECTION_THRESHOLD_PERCENT = 0.05


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def derive_v3_btc_environment_metrics(klines, *, now_ms):
    """Derive scorer input btc_trend from four consecutive closed 1h candles."""
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(klines, (list, tuple)):
        return {"status": "incomplete", "metrics": None, "missing": ["btc_1h_klines"]}

    parsed = []
    seen = set()
    for candle in klines:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "btc_environment_candle_format_invalid"}
        opened, closed, price = candle.get("open_time"), candle.get("close_time"), candle.get("close")
        if (
            isinstance(opened, bool) or not isinstance(opened, int)
            or isinstance(closed, bool) or not isinstance(closed, int)
            or opened <= 0 or opened % HOUR_MS
            or closed != opened + HOUR_MS - 1 or closed >= now_ms
            or opened in seen or not _finite_positive(price)
        ):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "btc_environment_timestamp_or_close_invalid"}
        seen.add(opened)
        parsed.append((opened, float(price)))

    parsed.sort(key=lambda item: item[0])
    if len(parsed) < REQUIRED_CANDLES:
        return {"status": "incomplete", "metrics": None,
                "missing": ["at_least_4_closed_btc_1h_candles"]}
    selected = parsed[-REQUIRED_CANDLES:]
    if any(cur[0] - prev[0] != HOUR_MS for prev, cur in zip(selected, selected[1:])):
        return {"status": "incomplete", "metrics": None,
                "reason": "btc_environment_1h_history_gap"}

    expected_latest = (now_ms // HOUR_MS) * HOUR_MS - HOUR_MS
    if selected[-1][0] != expected_latest:
        return {"status": "incomplete", "metrics": None,
                "reason": "btc_environment_latest_1h_candle_stale"}

    change = (selected[-1][1] / selected[0][1] - 1.0) * 100.0
    if not math.isfinite(change):
        return {"status": "invalid_data", "metrics": None,
                "reason": "btc_environment_return_non_finite"}
    direction = (
        "up" if change >= DIRECTION_THRESHOLD_PERCENT
        else ("down" if change <= -DIRECTION_THRESHOLD_PERCENT else "neutral")
    )
    return {
        "status": "success",
        "metrics": {"btc_trend": direction},
        "btc_3h_change_percent": change,
        "direction_threshold_percent": DIRECTION_THRESHOLD_PERCENT,
        "observation_count": REQUIRED_CANDLES,
        "interval": "1h",
        "latest_close_time_ms": selected[-1][0] + HOUR_MS - 1,
        "closed_candles_only": True,
    }
