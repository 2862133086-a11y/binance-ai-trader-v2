"""Validated closed-candle multi-timeframe trend directions for V3.0."""
from __future__ import annotations

import math

TIMEFRAMES = {
    "5m": {"interval_ms": 5 * 60 * 1000, "candle_count": 4},
    "15m": {"interval_ms": 15 * 60 * 1000, "candle_count": 4},
    "1h": {"interval_ms": 60 * 60 * 1000, "candle_count": 4},
}
DIRECTION_THRESHOLD_PERCENT = 0.05


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def _derive_timeframe(candles, *, now_ms, name, interval_ms, candle_count):
    if not isinstance(candles, (list, tuple)):
        return {"status": "incomplete", "missing": [f"{name}_klines"]}

    parsed = []
    seen = set()
    for candle in candles:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "reason": f"{name}_candle_format_invalid"}
        opened, closed, price = candle.get("open_time"), candle.get("close_time"), candle.get("close")
        if (
            isinstance(opened, bool) or not isinstance(opened, int)
            or isinstance(closed, bool) or not isinstance(closed, int)
            or opened <= 0 or opened % interval_ms
            or closed != opened + interval_ms - 1 or closed >= now_ms
            or opened in seen or not _finite_positive(price)
        ):
            return {"status": "invalid_data", "reason": f"{name}_timestamp_or_close_invalid"}
        seen.add(opened)
        parsed.append((opened, float(price)))

    parsed.sort(key=lambda item: item[0])
    if len(parsed) < candle_count:
        return {"status": "incomplete", "missing": [f"{name}_at_least_{candle_count}_closed_candles"]}

    selected = parsed[-candle_count:]
    if any(cur[0] - prev[0] != interval_ms for prev, cur in zip(selected, selected[1:])):
        return {"status": "incomplete", "reason": f"{name}_history_gap"}

    expected_latest = (now_ms // interval_ms) * interval_ms - interval_ms
    if selected[-1][0] != expected_latest:
        return {"status": "incomplete", "reason": f"{name}_latest_candle_stale"}

    change = (selected[-1][1] / selected[0][1] - 1.0) * 100.0
    if not math.isfinite(change):
        return {"status": "invalid_data", "reason": f"{name}_derived_return_non_finite"}
    direction = (
        "up" if change >= DIRECTION_THRESHOLD_PERCENT
        else ("down" if change <= -DIRECTION_THRESHOLD_PERCENT else "neutral")
    )
    return {
        "status": "success",
        "direction": direction,
        "change_percent": change,
        "observation_count": candle_count,
        "latest_close_time_ms": selected[-1][0] + interval_ms - 1,
    }


def derive_v3_multi_timeframe_metrics(klines_by_timeframe, *, now_ms):
    """Return trend_5m/15m/1h directions for the scorer.

    Direction is based on close-to-close percentage movement across the latest
    four fully closed candles per timeframe. Absolute changes below 0.05% are
    classified as neutral. Any missing, stale, malformed or gapped timeframe
    makes the combined adapter incomplete/invalid; no timeframe is fabricated.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(klines_by_timeframe, dict):
        return {"status": "incomplete", "metrics": None, "missing": ["klines_by_timeframe"]}

    results = {}
    for name, config in TIMEFRAMES.items():
        result = _derive_timeframe(
            klines_by_timeframe.get(name),
            now_ms=now_ms,
            name=name,
            interval_ms=config["interval_ms"],
            candle_count=config["candle_count"],
        )
        if result["status"] != "success":
            output = {"status": result["status"], "metrics": None, "timeframe": name}
            output.update({key: value for key, value in result.items() if key != "status"})
            return output
        results[name] = result

    metrics = {f"trend_{name}": results[name]["direction"] for name in TIMEFRAMES}
    return {
        "status": "success",
        "metrics": metrics,
        "timeframe_changes_percent": {
            name: results[name]["change_percent"] for name in TIMEFRAMES
        },
        "timeframe_observation_counts": {
            name: results[name]["observation_count"] for name in TIMEFRAMES
        },
        "latest_close_times_ms": {
            name: results[name]["latest_close_time_ms"] for name in TIMEFRAMES
        },
        "direction_threshold_percent": DIRECTION_THRESHOLD_PERCENT,
        "closed_candles_only": True,
    }
