"""Chronological out-of-sample validation for chart-pattern research candidates.

Input rows are a complete, timestamp-ordered evaluation universe, not only
successful detections. Labels and forward outcomes must be generated without
using information available after each row's decision timestamp.
"""
from __future__ import annotations

import math
from collections import defaultdict
from statistics import median

SUPPORTED_PATTERNS = frozenset({
    "bull_flag", "bear_flag", "symmetrical_triangle", "ascending_triangle",
    "descending_triangle", "horizontal_box", "rising_wedge", "falling_wedge",
    "head_shoulders_top", "inverse_head_shoulders",
    "double_top", "double_bottom",
})
MAX_ROWS = 500_000


def _finite(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be finite")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be finite") from None
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _rate(numerator, denominator):
    return round(numerator / denominator, 8) if denominator else None


def _distribution(values):
    if not values:
        return {"count": 0, "mean_r": None, "median_r": None,
                "p05_r": None, "p25_r": None, "p75_r": None, "p95_r": None}
    ordered = sorted(values)

    def quantile(p):
        position = (len(ordered) - 1) * p
        low = int(position)
        high = min(low + 1, len(ordered) - 1)
        weight = position - low
        return ordered[low] * (1 - weight) + ordered[high] * weight

    return {
        "count": len(ordered),
        "mean_r": round(sum(ordered) / len(ordered), 8),
        "median_r": round(median(ordered), 8),
        "p05_r": round(quantile(0.05), 8),
        "p25_r": round(quantile(0.25), 8),
        "p75_r": round(quantile(0.75), 8),
        "p95_r": round(quantile(0.95), 8),
    }


def _metrics(rows, positive_r_threshold):
    tp = fp = fn = tn = false_breakouts = 0
    returns = []
    by_regime = defaultdict(list)
    for row in rows:
        candidate = row["candidate"]
        positive = row["actual_positive"]
        if candidate and positive:
            tp += 1
        elif candidate:
            fp += 1
        elif positive:
            fn += 1
        else:
            tn += 1
        if candidate:
            if row["false_breakout"]:
                false_breakouts += 1
            returns.append(row["realized_r"])
            by_regime[row["regime"]].append(row["realized_r"])
    return {
        "observations": len(rows),
        "candidate_count": tp + fp,
        "actual_positive_count": tp + fn,
        "precision": _rate(tp, tp + fp),
        "recall": _rate(tp, tp + fn),
        "false_breakout_rate": _rate(false_breakouts, tp + fp),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "pnl_r_distribution": _distribution(returns),
        "market_regimes": {
            regime: _distribution(values)
            for regime, values in sorted(by_regime.items())
        },
    }


def evaluate_pattern_walk_forward(
    rows, *, pattern, min_train=500, test_size=100, embargo_bars=1,
    positive_r_threshold=0.0,
):
    """Evaluate one pattern with expanding chronological OOS windows.

    Each row represents one eligible decision timestamp in the evaluation
    universe. actual_positive is the independently labelled future event;
    candidate is the detector output available at decision time. realized_r
    is net of fees/slippage/funding and is required only for candidates.
    Embargo rows immediately before each test fold are excluded.
    """
    if pattern not in SUPPORTED_PATTERNS:
        raise ValueError("unsupported pattern")
    for name, value, minimum in (
        ("min_train", min_train, 20), ("test_size", test_size, 1),
        ("embargo_bars", embargo_bars, 0),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} is invalid")
    threshold = _finite(positive_r_threshold, "positive_r_threshold")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError("rows must be a non-empty bounded list")

    normalized = []
    previous_ts = None
    required = {"timestamp_ms", "candidate", "actual_positive", "regime"}
    for index, source in enumerate(rows):
        if not isinstance(source, dict) or not required.issubset(source):
            raise ValueError(f"row {index} is missing required fields")
        ts = source["timestamp_ms"]
        if isinstance(ts, bool) or not isinstance(ts, int) or ts < 0:
            raise ValueError(f"row {index} timestamp is invalid")
        if previous_ts is not None and ts <= previous_ts:
            raise ValueError("rows must be strictly chronological and unique")
        if not isinstance(source["candidate"], bool) or not isinstance(source["actual_positive"], bool):
            raise ValueError(f"row {index} labels must be booleans")
        regime = source["regime"]
        if not isinstance(regime, str) or not regime.strip() or len(regime) > 80:
            raise ValueError(f"row {index} regime is invalid")
        candidate = source["candidate"]
        false_breakout = source.get("false_breakout", False)
        if not isinstance(false_breakout, bool) or (false_breakout and not candidate):
            raise ValueError(f"row {index} false_breakout is invalid")
        realized_r = None
        if candidate:
            if "realized_r" not in source:
                raise ValueError(f"row {index} candidate lacks realized_r")
            realized_r = _finite(source["realized_r"], "realized_r")
        normalized.append({
            "timestamp_ms": ts, "candidate": candidate,
            "actual_positive": source["actual_positive"],
            "false_breakout": false_breakout, "regime": regime.strip(),
            "realized_r": realized_r,
        })
        previous_ts = ts

    if len(normalized) < min_train + embargo_bars + 1:
        raise ValueError("insufficient observations for chronological OOS validation")

    folds = []
    test_start = min_train + embargo_bars
    while test_start < len(normalized):
        test_end = min(test_start + test_size, len(normalized))
        test_rows = normalized[test_start:test_end]
        folds.append({
            "fold": len(folds) + 1,
            "train_observations": test_start - embargo_bars,
            "embargo_observations": embargo_bars,
            "test_start_ms": test_rows[0]["timestamp_ms"],
            "test_end_ms": test_rows[-1]["timestamp_ms"],
            "metrics": _metrics(test_rows, threshold),
        })
        test_start = test_end + embargo_bars

    all_oos = [row for fold in folds
               for row in normalized
               if fold["test_start_ms"] <= row["timestamp_ms"] <= fold["test_end_ms"]]
    aggregate = _metrics(all_oos, threshold)
    candidate_count = aggregate["candidate_count"]
    distribution = aggregate["pnl_r_distribution"]
    passed = (
        len(folds) >= 2 and candidate_count >= 30
        and aggregate["precision"] is not None
        and aggregate["recall"] is not None
        and distribution["mean_r"] is not None
        and distribution["mean_r"] > threshold
    )
    return {
        "status": "success",
        "pattern": pattern,
        "method": "expanding_chronological_walk_forward",
        "fold_count": len(folds),
        "oos_observations": len(all_oos),
        "metrics": aggregate,
        "folds": folds,
        "research_gate": "eligible_for_human_review" if passed else "not_validated",
        "gate_note": (
            "This conservative minimum gate is not proof of profitability; "
            "also require confidence intervals, costs, regime coverage, "
            "multiple-testing correction, and baseline comparison."
        ),
        "thresholds": {"positive_r_threshold": threshold,
                       "minimum_oos_candidates": 30, "minimum_folds": 2},
        "execution_enabled": False,
        "standalone_entry_enabled": False,
    }
