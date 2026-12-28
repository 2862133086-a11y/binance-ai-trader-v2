"""Validated 1h MA20/MA50 trend context for the isolated V3 scorer."""
from __future__ import annotations

import math

HOUR_MS = 60 * 60 * 1000
REQUIRED_CANDLES = 51
VALID_DIRECTIONS = {"up", "down", "neutral", "unknown"}


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def derive_v3_ma_trend_metrics(klines, *, now_ms, target_direction):
    """Derive the three boolean inputs used by V3's five-point MA component.

    1h closed candles are used for the auxiliary trend context. MA slopes
    compare each current rolling average with the same average one hour ago.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(target_direction, str) or target_direction not in VALID_DIRECTIONS:
        raise ValueError("target_direction must be up/down/neutral/unknown")
    if not isinstance(klines, (list, tuple)):
        return {"status": "incomplete", "metrics": None,
                "missing": ["1h_klines"]}

    parsed = []
    seen = set()
    for candle in klines:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "ma_candle_format_invalid"}
        opened = candle.get("open_time")
        closed = candle.get("close_time")
        close = candle.get("close")
        if (
            isinstance(opened, bool) or not isinstance(opened, int)
            or isinstance(closed, bool) or not isinstance(closed, int)
            or opened <= 0 or opened % HOUR_MS
            or closed != opened + HOUR_MS - 1 or closed >= now_ms
            or opened in seen or not _finite_positive(close)
        ):
            return {"status": "invalid_data", "metrics": None,
                    "reason": "ma_timestamp_or_close_invalid"}
        seen.add(opened)
        parsed.append((opened, float(close)))

    parsed.sort(key=lambda row: row[0])
    if len(parsed) < REQUIRED_CANDLES:
        return {"status": "incomplete", "metrics": None,
                "missing": ["at_least_51_closed_1h_candles"]}
    selected = parsed[-REQUIRED_CANDLES:]
    if any(
        current[0] - previous[0] != HOUR_MS
        for previous, current in zip(selected, selected[1:])
    ):
        return {"status": "incomplete", "metrics": None,
                "reason": "ma_1h_history_gap"}

    expected_latest = (now_ms // HOUR_MS) * HOUR_MS - HOUR_MS
    if selected[-1][0] != expected_latest:
        return {"status": "incomplete", "metrics": None,
                "reason": "ma_latest_1h_candle_stale"}

    closes = [row[1] for row in selected]
    ma20 = sum(closes[-20:]) / 20.0
    ma20_previous = sum(closes[-21:-1]) / 20.0
    ma50 = sum(closes[-50:]) / 50.0
    ma50_previous = sum(closes[-51:-1]) / 50.0
    latest_close = closes[-1]
    ma20_slope_percent = (ma20 / ma20_previous - 1.0) * 100.0
    ma50_slope_percent = (ma50 / ma50_previous - 1.0) * 100.0

    if target_direction == "up":
        ma_aligned = ma20 > ma50
        slopes_aligned = ma20_slope_percent > 0 and ma50_slope_percent > 0
        price_on_trend_side = latest_close > ma20 and latest_close > ma50
    elif target_direction == "down":
        ma_aligned = ma20 < ma50
        slopes_aligned = ma20_slope_percent < 0 and ma50_slope_percent < 0
        price_on_trend_side = latest_close < ma20 and latest_close < ma50
    else:
        ma_aligned = False
        slopes_aligned = False
        price_on_trend_side = False

    numeric = (ma20, ma50, latest_close, ma20_slope_percent, ma50_slope_percent)
    if any(not math.isfinite(value) for value in numeric):
        return {"status": "invalid_data", "metrics": None,
                "reason": "ma_derived_metric_non_finite"}

    return {
        "status": "success",
        "metrics": {
            "ma_aligned": ma_aligned,
            "ma_slopes_aligned": slopes_aligned,
            "price_on_trend_side": price_on_trend_side,
            "ma20_1h": ma20,
            "ma50_1h": ma50,
            "ma20_slope_1h_percent": ma20_slope_percent,
            "ma50_slope_1h_percent": ma50_slope_percent,
            "latest_close_1h": latest_close,
            "target_direction": target_direction,
        },
        "interval": "1h",
        "observation_count": REQUIRED_CANDLES,
        "latest_close_time_ms": selected[-1][0] + HOUR_MS - 1,
        "closed_candles_only": True,
    }
