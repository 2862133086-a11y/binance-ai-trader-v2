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
    "head_and_shoulders_top", "inverse_head_and_shoulders",
    "double_top", "double_bottom",
    "channel_upside_breakout", "channel_downside_breakout",
    "bullish_liquidity_sweep", "bearish_liquidity_sweep",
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


def _wilson_interval(successes, trials, *, z=1.959963984540054):
    """95% Wilson score interval for a binomial rate."""
    if trials <= 0:
        return None
    proportion = successes / trials
    denominator = 1 + z * z / trials
    center = (proportion + z * z / (2 * trials)) / denominator
    margin = z * math.sqrt(
        proportion * (1 - proportion) / trials + z * z / (4 * trials * trials)
    ) / denominator
    return [round(max(0.0, center - margin), 8),
            round(min(1.0, center + margin), 8)]


def _metrics(rows, positive_r_threshold):
    tp = fp = fn = tn = false_breakouts = 0
    returns = []
    by_regime = defaultdict(list)
    directional_tp = directional_fp = directional_fn = 0
    directional_candidates = directional_outcomes = 0
    directional_correct = 0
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
        future_direction = row.get("future_direction", "neutral")
        predicted_direction = row.get("predicted_direction")
        if future_direction in {"up", "down"}:
            directional_outcomes += 1
            if predicted_direction == future_direction:
                directional_tp += 1
                directional_correct += 1
            else:
                directional_fn += 1
                if predicted_direction in {"up", "down"}:
                    directional_fp += 1
        if candidate and future_direction in {"up", "down"}:
            directional_candidates += 1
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
        "confidence_intervals_95_wilson": {
            "precision": _wilson_interval(tp, tp + fp),
            "recall": _wilson_interval(tp, tp + fn),
            "false_breakout_rate": _wilson_interval(false_breakouts, tp + fp),
        },
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "event_detection_definition": "candidate versus future >= 1 ATR excursion in either direction; not directional accuracy",
        "directional_metrics": {
            "definition": "future horizon close displacement >= 1 ATR up/down; neutral outcomes excluded",
            "directional_precision": _rate(directional_tp, directional_candidates),
            "directional_recall": _rate(directional_tp, directional_outcomes),
            "directional_accuracy_on_labeled_candidates": _rate(directional_correct, directional_candidates),
            "confidence_intervals_95_wilson": {
                "directional_precision": _wilson_interval(directional_tp, directional_candidates),
                "directional_recall": _wilson_interval(directional_tp, directional_outcomes),
                "directional_accuracy_on_labeled_candidates": _wilson_interval(directional_correct, directional_candidates),
            },
            "labeled_future_direction_count": directional_outcomes,
            "candidate_with_labeled_future_direction_count": directional_candidates,
            "confusion": {"tp": directional_tp, "fp": directional_fp, "fn": directional_fn},
        },
        "candidate_positive_net_r_rate": _rate(sum(value > positive_r_threshold for value in returns), len(returns)),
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
        future_direction = source.get("future_direction", "neutral")
        predicted_direction = source.get("predicted_direction")
        if future_direction not in {"up", "down", "neutral"}:
            raise ValueError(f"row {index} future_direction is invalid")
        if predicted_direction not in {None, "up", "down"}:
            raise ValueError(f"row {index} predicted_direction is invalid")
        realized_r = None
        if candidate:
            if "realized_r" not in source:
                raise ValueError(f"row {index} candidate lacks realized_r")
            realized_r = _finite(source["realized_r"], "realized_r")
        normalized.append({
            "timestamp_ms": ts, "candidate": candidate,
            "actual_positive": source["actual_positive"],
            "false_breakout": false_breakout, "regime": regime.strip(),
            "predicted_direction": predicted_direction,
            "future_direction": future_direction,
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


def _atr_from_klines(klines, period):
    ranges = []
    for index, candle in enumerate(klines):
        high, low = float(candle["high"]), float(candle["low"])
        previous = float(klines[index - 1]["close"]) if index else float(candle["close"])
        ranges.append(max(high - low, abs(high - previous), abs(low - previous)))
    return sum(ranges[-period:]) / period


def _market_regime(klines, *, atr_period=14, trend_bars=20):
    """Past-only coarse regime label; no future observations are consulted."""
    window = klines[-max(atr_period + 1, trend_bars + 1, 50):]
    period = min(atr_period, len(window))
    atr = _atr_from_klines(window, period)
    close = float(window[-1]["close"])
    prior = float(window[-min(trend_bars + 1, len(window))]["close"])
    displacement = close - prior
    if displacement > atr * 1.5:
        trend = "trend_up"
    elif displacement < -atr * 1.5:
        trend = "trend_down"
    else:
        trend = "range"
    current_atr_pct = atr / close if close > 0 else 0.0
    historical_atr_pcts = []
    for end in range(period, len(window) + 1):
        sample = window[max(0, end - period - 1):end]
        sample_atr = _atr_from_klines(sample, min(period, len(sample)))
        sample_close = float(sample[-1]["close"])
        if sample_close > 0:
            historical_atr_pcts.append(sample_atr / sample_close)
    baseline = sorted(historical_atr_pcts)
    median_atr_pct = baseline[len(baseline) // 2] if baseline else current_atr_pct
    volatility = "high_vol" if current_atr_pct > median_atr_pct * 1.25 else "low_vol"
    return f"{trend}_{volatility}"


def build_pattern_evaluation_rows(
    klines, *, pattern, detector, detector_kwargs=None,
    lookahead_bars=12, atr_period=14, max_history_bars=200,
    large_move_atr=1.0, target_r=1.5, fallback_stop_atr=1.0,
    round_trip_cost_bps=0.0, funding_cost_r=0.0,
):
    """Replay a detector on every timestamp and create independent future labels.

    actual_positive means the future window expands at least large_move_atr
    from the decision close in either direction. This detector-independent
    label measures large-move event coverage; directional correctness and
    trade outcomes are reported separately in R. Entry is next-candle open.
    A valid detector invalidation level is used as stop; otherwise an ATR
    proxy is used. If stop and target are both touched in one candle, stop
    is assumed first. Future candles are never passed to the detector.
    """
    if pattern not in SUPPORTED_PATTERNS:
        raise ValueError("unsupported pattern")
    if not callable(detector):
        raise ValueError("detector must be callable")
    if not isinstance(klines, list) or len(klines) < 50:
        raise ValueError("at least 50 historical candles are required")
    for name, value, minimum in (
        ("lookahead_bars", lookahead_bars, 1),
        ("atr_period", atr_period, 2),
        ("max_history_bars", max_history_bars, 20),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} is invalid")
    for name, value in (
        ("large_move_atr", large_move_atr),
        ("target_r", target_r),
        ("fallback_stop_atr", fallback_stop_atr),
        ("round_trip_cost_bps", round_trip_cost_bps),
        ("funding_cost_r", funding_cost_r),
    ):
        normalized_value = _finite(value, name)
        if name in {"round_trip_cost_bps", "funding_cost_r"}:
            if normalized_value < 0:
                raise ValueError(f"{name} must be non-negative")
        elif normalized_value <= 0:
            raise ValueError(f"{name} must be positive")
    timestamps = []
    for index, candle in enumerate(klines):
        if not isinstance(candle, dict) or not {
            "open_time", "close_time", "open", "high", "low", "close", "volume"
        }.issubset(candle):
            raise ValueError(f"candle {index} is malformed")
        if not all(math.isfinite(float(candle[key])) for key in ("open", "high", "low", "close", "volume")):
            raise ValueError(f"candle {index} contains non-finite values")
        if candle["close_time"] < candle["open_time"]:
            raise ValueError(f"candle {index} has invalid timestamps")
        if timestamps and candle["open_time"] <= timestamps[-1]:
            raise ValueError("candles must be strictly chronological")
        timestamps.append(candle["open_time"])
    rows = []
    first = max(atr_period + 2, 40)
    last = len(klines) - lookahead_bars - 1
    for index in range(first, last + 1):
        history = klines[max(0, index - max_history_bars + 1):index + 1]
        current = history[-1]
        atr = _atr_from_klines(history, min(atr_period, len(history)))
        if atr <= 0:
            continue
        try:
            result = detector(history, **(detector_kwargs or {}))
        except (ValueError, TypeError, KeyError, ArithmeticError):
            continue
        if not isinstance(result, dict) or result.get("lookahead_safe") is not True:
            raise ValueError("detector must return lookahead_safe research metadata")
        candidate = result.get("status") == "confirmed" and result.get("pattern") == pattern
        future = klines[index + 1:index + lookahead_bars + 1]
        close = float(current["close"])
        future_high = max(float(item["high"]) for item in future)
        future_low = min(float(item["low"]) for item in future)
        actual_positive = (
            future_high - close >= atr * large_move_atr
            or close - future_low >= atr * large_move_atr
        )
        future_close = float(future[-1]["close"])
        displacement = future_close - close
        if displacement >= atr * large_move_atr:
            future_direction = "up"
        elif displacement <= -atr * large_move_atr:
            future_direction = "down"
        else:
            future_direction = "neutral"
        predicted_direction = None
        realized_r = None
        false_breakout = False
        if candidate:
            direction = str(result.get("direction", result.get("signal", ""))).lower()
            if any(token in direction for token in ("bull", "up", "long")):
                sign = 1.0
            elif any(token in direction for token in ("bear", "down", "short")):
                sign = -1.0
            else:
                raise ValueError("confirmed candidate lacks a recognized direction")
            predicted_direction = "up" if sign > 0 else "down"
            entry = float(future[0]["open"])
            raw_stop = result.get("invalidation_level", result.get("invalidation_reference"))
            try:
                stop = float(raw_stop)
            except (TypeError, ValueError, OverflowError):
                stop = entry - sign * atr * fallback_stop_atr
            if not math.isfinite(stop) or (entry - stop) * sign <= 0:
                stop = entry - sign * atr * fallback_stop_atr
            risk = abs(entry - stop)
            target = entry + sign * risk * target_r
            exit_price = float(future[-1]["close"])
            realized_r = (exit_price - entry) * sign / risk
            for candle in future:
                high, low = float(candle["high"]), float(candle["low"])
                stop_hit = low <= stop if sign > 0 else high >= stop
                target_hit = high >= target if sign > 0 else low <= target
                if stop_hit:
                    realized_r = -1.0
                    false_breakout = True
                    break
                if target_hit:
                    realized_r = target_r
                    break
            cost_r = (entry * round_trip_cost_bps / 10_000) / risk
            realized_r = _finite(realized_r - cost_r - funding_cost_r, "realized_r")
        rows.append({
            "timestamp_ms": int(current["close_time"]),
            "candidate": candidate,
            "actual_positive": bool(actual_positive),
            "false_breakout": false_breakout,
            "predicted_direction": predicted_direction,
            "future_direction": future_direction,
            "realized_r": realized_r,
            "regime": _market_regime(history, atr_period=atr_period),
        })
    if not rows:
        raise ValueError("no eligible replay rows were generated")
    return rows
