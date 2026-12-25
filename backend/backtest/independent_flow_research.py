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


def aggregate_aggtrade_order_flow(events, *, bucket_ms=60_000):
    """Aggregate validated aggTrade events into aggressor-flow buckets.

    buyer_is_maker=True means the buyer was passive, so the seller initiated.
    This is trade-flow imbalance, not full order-book order flow.
    """
    if not isinstance(events, list) or not events or len(events) > 500_000:
        raise ValueError("events must be a non-empty bounded list")
    if isinstance(bucket_ms, bool) or not isinstance(bucket_ms, int) or bucket_ms < 1_000:
        raise ValueError("bucket_ms must be at least 1000")
    buckets, previous, symbol = {}, None, None
    for event in events:
        required = {"symbol", "trade_id", "timestamp_ms", "price", "quantity", "buyer_is_maker"}
        if not isinstance(event, dict) or not required.issubset(event):
            raise ValueError("malformed aggTrade event")
        current_symbol = event["symbol"]
        if not isinstance(current_symbol, str) or not current_symbol.isalnum():
            raise ValueError("invalid aggTrade symbol")
        symbol = current_symbol.upper() if symbol is None else symbol
        if symbol != current_symbol.upper():
            raise ValueError("mixed symbols are not allowed")
        ts, trade_id = event["timestamp_ms"], event["trade_id"]
        if (isinstance(ts, bool) or not isinstance(ts, int) or ts < 0
                or isinstance(trade_id, bool) or not isinstance(trade_id, int)
                or trade_id < 0 or (previous is not None and
                (ts < previous[0] or trade_id <= previous[1]))):
            raise ValueError("aggTrade rows must be chronological with increasing IDs")
        if not isinstance(event["buyer_is_maker"], bool):
            raise ValueError("buyer_is_maker must be boolean")
        try:
            price, quantity = float(event["price"]), float(event["quantity"])
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid aggTrade price or quantity") from None
        if not math.isfinite(price) or not math.isfinite(quantity) or price <= 0 or quantity <= 0:
            raise ValueError("invalid aggTrade price or quantity")
        notional, key = price * quantity, ts // bucket_ms * bucket_ms
        row = buckets.setdefault(key, {
            "bucket_start_ms": key, "symbol": symbol, "trade_count": 0,
            "aggressive_buy_notional": 0.0, "aggressive_sell_notional": 0.0,
            "aggressive_buy_quantity": 0.0, "aggressive_sell_quantity": 0.0,
        })
        side = "sell" if event["buyer_is_maker"] else "buy"
        row[f"aggressive_{side}_notional"] += notional
        row[f"aggressive_{side}_quantity"] += quantity
        row["trade_count"] += 1
        previous = (ts, trade_id)
    result = []
    for key in sorted(buckets):
        row = buckets[key]
        total = row["aggressive_buy_notional"] + row["aggressive_sell_notional"]
        row["total_notional"] = total
        row["signed_notional_imbalance"] = (
            (row["aggressive_buy_notional"] - row["aggressive_sell_notional"]) / total
            if total else None
        )
        row["source"] = "binance_public_aggTrade"
        row["coverage"] = "aggregated_trades_only_not_full_order_book"
        row["execution_enabled"] = False
        result.append(row)
    return result
