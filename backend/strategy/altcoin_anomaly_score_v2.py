"""Versioned 100-point altcoin anomaly-strength scoring (research-only).

All seven input metrics are mandatory. Missing/stale/invalid inputs produce no
aggregate score; this avoids silently treating unavailable market data as zero.
Thresholds are initial calibration defaults and must be validated out of sample.
"""
from __future__ import annotations

import math

WEIGHTS = {
    "price_volatility": 20.0,
    "volume_anomaly": 20.0,
    "moving_average_deviation": 15.0,
    "open_interest_change": 20.0,
    "taker_pressure": 10.0,
    "crowding_funding": 5.0,
    "order_book_liquidity_change": 10.0,
}
REQUIRED_METRICS = (
    "price_change_percent",
    "realized_volatility_ratio",
    "volume_ratio",
    "moving_average_deviation_percent",
    "open_interest_change_percent",
    "taker_buy_ratio",
    "funding_rate",
    "long_short_ratio",
    "order_book_depth_change_percent",
    "spread_change_percent",
)


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _clamp_ratio(value, threshold):
    return min(1.0, max(0.0, abs(value) / threshold))


def score_altcoin_anomaly_v2(metrics):
    """Return the 0-100 research score, direction, and explicit data status.

    Percent fields are percentage points (e.g. 3.0 means 3%); funding_rate is
    Binance's decimal rate (e.g. 0.0001 means 0.01%); taker_buy_ratio is [0, 1].
    Ratios are positive multiples. Long/short ratio is a positive ratio.
    """
    if not isinstance(metrics, dict):
        raise ValueError("metrics必须是字典")

    missing = [key for key in REQUIRED_METRICS if key not in metrics or metrics[key] is None]
    components = {key: None for key in WEIGHTS}
    if missing:
        return {
            "status": "incomplete",
            "anomaly_score": None,
            "score_components": components,
            "missing_metrics": missing,
            "direction": "unknown",
            "short_executable": False,
        }

    invalid = [key for key in REQUIRED_METRICS if not _finite(metrics[key])]
    if invalid:
        return {
            "status": "invalid_data",
            "anomaly_score": None,
            "score_components": components,
            "invalid_metrics": invalid,
            "direction": "unknown",
            "short_executable": False,
        }

    m = {key: float(metrics[key]) for key in REQUIRED_METRICS}
    if (
        m["realized_volatility_ratio"] < 0
        or m["volume_ratio"] < 0
        or m["taker_buy_ratio"] < 0
        or m["taker_buy_ratio"] > 1
        or m["long_short_ratio"] <= 0
        or m["order_book_depth_change_percent"] < -100
        or m["spread_change_percent"] < -100
    ):
        return {
            "status": "invalid_data",
            "anomaly_score": None,
            "score_components": components,
            "invalid_metrics": ["metric_out_of_range"],
            "direction": "unknown",
            "short_executable": False,
        }

    # Initial thresholds: +/-20% price move, 3x realized volatility,
    # 5x volume, 15% MA distance, +/-20% OI, 25pp taker imbalance,
    # 0.10% funding and 2.5x long/short ratio, 50% depth / 100% spread change.
    price_part = _clamp_ratio(m["price_change_percent"], 20.0)
    volatility_part = _clamp_ratio(m["realized_volatility_ratio"] - 1.0, 2.0)
    volume_part = _clamp_ratio(m["volume_ratio"] - 1.0, 4.0)
    ma_part = _clamp_ratio(m["moving_average_deviation_percent"], 15.0)
    oi_part = _clamp_ratio(m["open_interest_change_percent"], 20.0)
    taker_part = min(1.0, abs(m["taker_buy_ratio"] - 0.5) / 0.25)
    funding_part = _clamp_ratio(m["funding_rate"], 0.001)
    crowd_ratio_part = _clamp_ratio(m["long_short_ratio"] - 1.0, 1.5)
    depth_part = _clamp_ratio(m["order_book_depth_change_percent"], 50.0)
    spread_part = _clamp_ratio(m["spread_change_percent"], 100.0)

    components = {
        "price_volatility": round((price_part + volatility_part) * 10.0, 2),
        "volume_anomaly": round(volume_part * 20.0, 2),
        "moving_average_deviation": round(ma_part * 15.0, 2),
        "open_interest_change": round(oi_part * 20.0, 2),
        "taker_pressure": round(taker_part * 10.0, 2),
        "crowding_funding": round((funding_part + crowd_ratio_part) * 2.5, 2),
        "order_book_liquidity_change": round((depth_part + spread_part) * 5.0, 2),
    }
    score = round(math.fsum(components.values()), 2)
    direction = (
        "up" if m["price_change_percent"] > 0
        else "down" if m["price_change_percent"] < 0
        else "neutral"
    )
    return {
        "status": "success",
        "model_version": 2,
        "anomaly_score": min(100.0, max(0.0, score)),
        "score_components": components,
        "direction": direction,
        "short_executable": False,
        "research_only": True,
        "threshold_profile": "initial_v1",
    }
