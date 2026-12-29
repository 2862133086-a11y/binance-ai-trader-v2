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
    mark_price = _finite_number(snapshot.get("markPrice"))
    index_price = _finite_number(snapshot.get("indexPrice"))
    funding_info = snapshot.get("funding_info")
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
    if mark_price is None or index_price is None or mark_price <= 0 or index_price <= 0:
        return {"status": "invalid_data", "metrics": None,
                "reason": "mark_or_index_price_missing_or_invalid"}
    if not isinstance(funding_info, dict) or funding_info.get("symbol") != symbol:
        return {"status": "incomplete", "metrics": None,
                "reason": "funding_info_metadata_missing_or_mismatched"}

    interval = funding_info.get("fundingIntervalHours")
    cap = _finite_number(funding_info.get("adjustedFundingRateCap"))
    floor = _finite_number(funding_info.get("adjustedFundingRateFloor"))
    update_time = funding_info.get("updateTime")
    # Binance documents updateTime as optional for /fapi/v1/fundingInfo;
    # records without it are valid when the schedule and bounds are present.
    # If supplied, however, it must be a positive, plausible millisecond time.
    update_time_valid = (
        update_time is None
        or (
            isinstance(update_time, int)
            and not isinstance(update_time, bool)
            and 0 < update_time <= now_ms + FUTURE_TIMESTAMP_TOLERANCE_MS
        )
    )
    if (isinstance(interval, bool) or not isinstance(interval, int) or not 1 <= interval <= 24
            or cap is None or floor is None or floor >= cap
            or not update_time_valid):
        return {"status": "invalid_data", "metrics": None,
                "reason": "funding_info_metadata_invalid"}
    basis = (mark_price / index_price - 1.0) * 100.0

    return {
        "status": "success",
        "metrics": {
            "funding_rate": funding_rate,
            "funding_interval_hours": interval,
            "funding_rate_cap": cap,
            "funding_rate_floor": floor,
            "mark_price": mark_price,
            "index_price": index_price,
            "mark_index_basis_percent": basis,
            "funding_info_update_time_ms": update_time,
            "funding_rate_within_exchange_bounds": floor <= funding_rate <= cap,
        },
        "symbol": symbol,
        "snapshot_time_ms": event_time,
        "next_funding_time_ms": next_funding_time,
        "snapshot_age_ms": max(0, age),
        "source": "binance_usdm_premium_index",
        "funding_rate_unit": "decimal_fraction",
    }
