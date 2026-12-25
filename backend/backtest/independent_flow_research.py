"""Independent, non-executable research for on-chain/liquidation/order-flow features.

This module evaluates whether point-in-time features add forward-return
information. It does not infer wallet identity, exchange-wide liquidation
totals, or causality from coincident price moves.
"""
from __future__ import annotations

import math
from statistics import mean


def evaluate_feature_forward_returns(rows, *, feature, horizon_ms,
                                     min_observations=30):
    if not isinstance(rows, list) or len(rows) < min_observations:
        raise ValueError("insufficient research observations")
    if not isinstance(feature, str) or not feature.strip():
        raise ValueError("feature name is required")
    if isinstance(horizon_ms, bool) or not isinstance(horizon_ms, int) or horizon_ms <= 0:
        raise ValueError("horizon_ms must be positive")
    values = []
    previous = -1
    for row in rows:
        if not isinstance(row, dict) or not {"timestamp_ms", "feature_value", "forward_return"} <= set(row):
            raise ValueError("malformed feature row")
        ts = row["timestamp_ms"]
        if isinstance(ts, bool) or not isinstance(ts, int) or ts <= previous:
            raise ValueError("rows must be strictly chronological")
        x, y = float(row["feature_value"]), float(row["forward_return"])
        if not math.isfinite(x) or not math.isfinite(y):
            raise ValueError("non-finite feature or return")
        values.append((x, y))
        previous = ts
    ordered = sorted(x for x, _ in values)
    median_x = ordered[len(ordered) // 2]
    low = [y for x, y in values if x <= median_x]
    high = [y for x, y in values if x > median_x]
    if not low or not high:
        raise ValueError("feature has no usable cross-sectional variation")
    high_mean, low_mean = mean(high), mean(low)
    return {
        "status": "research_only",
        "feature": feature,
        "horizon_ms": horizon_ms,
        "sample_count": len(values),
        "split": "within_sample_median_diagnostic",
        "high_feature_count": len(high), "low_feature_count": len(low),
        "high_feature_mean_forward_return": high_mean,
        "low_feature_mean_forward_return": low_mean,
        "mean_return_spread": high_mean - low_mean,
        "correlation": _correlation([x for x, _ in values], [y for _, y in values]),
        "execution_enabled": False,
        "predictive_validity": "not_established_without_chronological_oos_and_costs",
        "limitations": [
            "Feature timestamps must precede the entire forward-return horizon.",
            "On-chain exchange labels and wallet attribution may be incomplete.",
            "Public liquidation feeds are partial and venue-specific.",
            "AggTrades are not a complete order book or cancellation feed.",
            "Use chronological OOS folds, fees, slippage, regime controls and multiple-testing correction.",
        ],
    }


def _correlation(xs, ys):
    mx, my = mean(xs), mean(ys)
    dx = [x - mx for x in xs]
    dy = [y - my for y in ys]
    denominator = math.sqrt(sum(x*x for x in dx) * sum(y*y for y in dy))
    return sum(x*y for x, y in zip(dx, dy)) / denominator if denominator else None
