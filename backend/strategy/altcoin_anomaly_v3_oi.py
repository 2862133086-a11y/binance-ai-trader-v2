"""Validated Binance 15m open-interest derivations for V3 research.

Consumes normalized public open-interest history records; no network or order
execution is performed in this module.
"""
from __future__ import annotations

import math

INTERVAL_MS = 15 * 60 * 1000
MAX_FUTURE_SKEW_MS = 5 * 60 * 1000
MAX_STALENESS_MS = 30 * 60 * 1000


def _finite_positive(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
        and float(value) > 0
    )


def derive_v3_open_interest_metrics(records, *, now_ms, price_change_1h_percent):
    """Derive 1h OI growth and four consecutive 15m OI changes.

    Five consecutive, timestamp-aligned 15m observations are required. The
    latest observation must be current enough to represent the latest closed
    15m interval. Missing, stale, duplicated, or malformed data fails closed.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if (
        isinstance(price_change_1h_percent, bool)
        or not isinstance(price_change_1h_percent, (int, float))
        or not math.isfinite(float(price_change_1h_percent))
    ):
        raise ValueError("price_change_1h_percent must be finite")
    if not isinstance(records, (list, tuple)):
        return {"status": "incomplete", "metrics": None, "missing": ["open_interest_history"]}

    parsed = []
    seen = set()
    for item in records:
        if not isinstance(item, dict):
            return {"status": "invalid_data", "metrics": None, "reason": "OI记录格式无效"}
        timestamp = item.get("timestamp")
        oi = item.get("open_interest")
        if (
            isinstance(timestamp, bool)
            or not isinstance(timestamp, int)
            or timestamp <= 0
            or timestamp in seen
            or timestamp % INTERVAL_MS != 0
            or not _finite_positive(oi)
        ):
            return {"status": "invalid_data", "metrics": None, "reason": "OI时间戳或数值无效"}
        if timestamp - now_ms > MAX_FUTURE_SKEW_MS:
            return {"status": "invalid_data", "metrics": None, "reason": "OI记录时间超前"}
        seen.add(timestamp)
        parsed.append((timestamp, float(oi)))

    parsed.sort(key=lambda row: row[0])
    if len(parsed) < 5:
        return {"status": "incomplete", "metrics": None, "missing": ["five_15m_oi_observations"]}
    selected = parsed[-5:]
    if any(
        current[0] - previous[0] != INTERVAL_MS
        for previous, current in zip(selected, selected[1:])
    ):
        return {"status": "incomplete", "metrics": None, "reason": "最近5个OI观测存在15m时间缺口"}

    latest_timestamp, latest_oi = selected[-1]
    age_ms = now_ms - latest_timestamp
    if age_ms < -MAX_FUTURE_SKEW_MS or age_ms > MAX_STALENESS_MS:
        return {"status": "incomplete", "metrics": None, "reason": "最新OI数据陈旧或时间无效"}

    first_oi = selected[0][1]
    oi_change_1h = (latest_oi - first_oi) / first_oi * 100.0
    interval_changes = [
        (current[1] - previous[1]) / previous[1] * 100.0
        for previous, current in zip(selected, selected[1:])
    ]
    values = [oi_change_1h, *interval_changes]
    if any(not math.isfinite(value) for value in values):
        return {"status": "invalid_data", "metrics": None, "reason": "OI变化率计算结果无效"}

    return {
        "status": "success",
        "metrics": {
            "oi_change_1h_percent": oi_change_1h,
            "price_change_1h_percent": float(price_change_1h_percent),
            "oi_change_last_4_percent": interval_changes,
        },
        "source": "binance_futures_open_interest_hist",
        "period": "15m",
        "observation_count": 5,
        "first_timestamp_ms": selected[0][0],
        "latest_timestamp_ms": latest_timestamp,
        "latest_age_ms": age_ms,
    }
