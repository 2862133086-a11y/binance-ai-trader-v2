"""Independent, non-executable research for on-chain/liquidation/order-flow features.

This module evaluates whether point-in-time features add forward-return
information. It does not infer wallet identity, exchange-wide liquidation
totals, or causality from coincident price moves.
"""
from __future__ import annotations

import math
from statistics import mean


def evaluate_feature_forward_returns(rows, *, feature, horizon_ms,
                                     min_observations=30, train_size=20, test_size=10):
    if not isinstance(rows, list) or len(rows) < min_observations:
        raise ValueError("insufficient research observations")
    if not isinstance(feature, str) or not feature.strip():
        raise ValueError("feature name is required")
    if isinstance(horizon_ms, bool) or not isinstance(horizon_ms, int) or horizon_ms <= 0:
        raise ValueError("horizon_ms must be positive")
    if isinstance(train_size, bool) or not isinstance(train_size, int) or train_size < 10:
        raise ValueError("train_size must be at least 10")
    if isinstance(test_size, bool) or not isinstance(test_size, int) or test_size < 1:
        raise ValueError("test_size must be positive")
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
    folds = []
    cursor = train_size
    while cursor < len(values):
        train = values[:cursor]
        test = values[cursor:cursor + test_size]
        threshold = sorted(x for x, _ in train)[(len(train) - 1) // 2]
        high = [y for x, y in test if x > threshold]
        low = [y for x, y in test if x <= threshold]
        if high and low:
            folds.append({
                "fold": len(folds) + 1,
                "train_count": len(train),
                "test_count": len(test),
                "train_median_threshold": threshold,
                "high_feature_mean_forward_return": mean(high),
                "low_feature_mean_forward_return": mean(low),
                "mean_return_spread": mean(high) - mean(low),
            })
        cursor += test_size
    if not folds:
        raise ValueError("no OOS fold contains both high and low feature observations")
    spreads = [fold["mean_return_spread"] for fold in folds]
    return {
        "status": "research_only",
        "feature": feature,
        "horizon_ms": horizon_ms,
        "sample_count": len(values),
        "split": "expanding_chronological_oos",
        "fold_count": len(folds),
        "oos_mean_return_spread": mean(spreads),
        "positive_spread_fold_ratio": sum(x > 0 for x in spreads) / len(spreads),
        "oos_folds": folds,
        "execution_enabled": False,
        "predictive_validity": "not_established_without_cost_calibration_regime_controls_and_multiple_testing_correction",
        "limitations": [
            "Feature timestamps must precede the entire forward-return horizon.",
            "Forward returns must be net of fees, slippage and funding before conclusions.",
            "On-chain exchange labels and wallet attribution may be incomplete.",
            "Public liquidation feeds are partial and venue-specific.",
            "AggTrades are not a complete order book or cancellation feed.",
            "Compare against unconditional and volatility-matched baselines.",
        ],
    }
