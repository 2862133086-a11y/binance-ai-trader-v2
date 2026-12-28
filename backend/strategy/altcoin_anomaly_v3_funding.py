"""Validated Binance USD-M premium-index funding metrics for V3.0."""
from __future__ import annotations

import math

MAX_SNAPSHOT_AGE_MS = 5 * 60 * 1000
FUTURE_TIMESTAMP_TOLERANCE_MS = 5 * 60 * 1000


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def derive_v3_funding_metrics(snapshot, *, now_ms, expected_symbol=None):
    """Extract a fresh lastFundingRate from Binance USD-M premiumIndex data.

    Binance returns fundingRate and millisecond timestamps as strings in the
    public premium-index response. The adapter normalizes the rate to a float
    and fails closed on stale, future-dated or malformed snapshots.
    """
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if not isinstance(snapshot, dict):
        return {"status": "incomplete", "metrics": None,
                "missing": ["premium_index_snapshot"]}

    symbol = snapshot.get("symbol")
    if expected_symbol is not None and symbol != expected_symbol:
        return {"status": "invalid_data", "metrics": None,
                "reason": "funding_symbol_mismatch"}
    if not isinstance(symbol, str) or not symbol:
        return {"status": "invalid_data", "metrics": None,
                "reason": "funding_symbol_missing"}

    funding_rate = _finite_number(snapshot.get("lastFundingRate"))
    if funding_rate is None:
        return {"status": "invalid_data", "metrics": None,
                "reason": "last_funding_rate_missing_or_invalid"}

    event_time = snapshot.get("time")
    next_funding_time = snapshot.get("nextFundingTime")
    if (
        isinstance(event_time, bool) or not isinstance(event_time, int)
        or event_time <= 0
        or isinstance(next_funding_time, bool)
        or not isinstance(next_funding_time, int)
        or next_funding_time <= 0
    ):
        return {"status": "invalid_data", "metrics": None,
                "reason": "funding_timestamp_invalid"}

    age = now_ms - event_time
    if age < -FUTURE_TIMESTAMP_TOLERANCE_MS:
        return {"status": "invalid_data", "metrics": None,
                "reason": "funding_snapshot_from_future"}
    if age > MAX_SNAPSHOT_AGE_MS:
        return {"status": "incomplete", "metrics": None,
                "reason": "funding_snapshot_stale"}
    if next_funding_time <= event_time:
        return {"status": "invalid_data", "metrics": None,
                "reason": "next_funding_time_not_after_snapshot"}

    return {
        "status": "success",
        "metrics": {"funding_rate": funding_rate},
        "symbol": symbol,
        "snapshot_time_ms": event_time,
        "next_funding_time_ms": next_funding_time,
        "snapshot_age_ms": max(0, age),
        "source": "binance_usdm_premium_index",
        "funding_rate_unit": "decimal_fraction",
    }
