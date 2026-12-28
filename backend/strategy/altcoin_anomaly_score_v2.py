"""Versioned 100-point altcoin anomaly-strength scoring (research-only)."""
from __future__ import annotations

import math
import statistics
import time

WEIGHTS = {
    "volume_anomaly": 14.0,
    "price_relative_strength": 10.0,
    "open_interest_change": 12.0,
    "taker_flow": 13.0,
    "order_book_depth_spread": 10.0,
    "volatility_breakout": 12.0,
    "ma_deviation": 10.0,
    "three_day_quote_volume_expansion": 19.0,
}
REQUIRED_METRICS = (
    "volume_ratio",
    "volume_change_ratio",
    "price_change_percent",
    "relative_strength_percent",
    "open_interest_change_percent",
    "taker_buy_ratio",
    "order_book_depth_change_percent",
    "spread_change_percent",
    "realized_volatility_ratio",
    "range_breakout_percent",
    "ma20_deviation_percent",
    "ma50_deviation_percent",
    "three_day_quote_volume_ratio",
)
REQUIRED_TIMESTAMP_SOURCES = (
    "price_volume",
    "open_interest",
    "order_book",
    "quote_volume_3d",
)
MAX_AGE_MS = {
    "price_volume": 10 * 60 * 1000,
    "open_interest": 15 * 60 * 1000,
    "order_book": 90 * 1000,
    "quote_volume_3d": 10 * 60 * 1000,
}


def _finite(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _clamp_ratio(value, threshold):
    return min(1.0, max(0.0, abs(value) / threshold))


def derive_price_volume_metrics(klines):
    """Derive 1h price move, realized-vol ratio, volume ratio, MA distance and taker ratio.

    Requires 100 closed candles. Taker-buy base volume is optional; missing
    flow is handled as a non-critical data-quality issue. All calculations use
    closed-candle records from the normalized Kline provider.
    """
    if not isinstance(klines, list) or len(klines) < 100:
        return {
            "status": "incomplete",
            "metrics": {},
            "timestamp_ms": None,
            "missing_metrics": ["at_least_100_closed_klines"],
        }
    candles = klines[-100:]
    closes, highs, lows, volumes, taker_volumes = [], [], [], [], []
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        close = candle.get("close")
        high = candle.get("high")
        low = candle.get("low")
        volume = candle.get("volume")
        taker = candle.get("taker_buy_base_volume")
        if (not _finite(close) or not _finite(high) or not _finite(low)
                or not _finite(volume) or close <= 0 or low <= 0 or high < low
                or close < low or close > high or volume < 0):
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        if taker is not None and (
            not _finite(taker) or taker < 0 or taker > volume
        ):
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        closes.append(float(close))
        highs.append(float(high))
        lows.append(float(low))
        volumes.append(float(volume))
        taker_volumes.append(None if taker is None else float(taker))

    timestamp = candles[-1].get("close_time")
    if (
        isinstance(timestamp, bool) or not isinstance(timestamp, int)
        or timestamp <= 0
    ):
        return {
            "status": "incomplete",
            "metrics": {},
            "timestamp_ms": None,
            "missing_metrics": ["price_volume_timestamp"],
        }

    returns = [
        math.log(closes[index] / closes[index - 1])
        for index in range(1, len(closes))
    ]
    recent_returns = returns[-12:]
    baseline_returns = returns[-60:-12]
    recent_rv = math.sqrt(math.fsum(value * value for value in recent_returns) / 12)
    baseline_rv = math.sqrt(
        math.fsum(value * value for value in baseline_returns) / len(baseline_returns)
    )
    baseline_volume = statistics.median(volumes[-32:-12])
    recent_volume = math.fsum(volumes[-12:]) / 12
    if baseline_rv <= 0 or baseline_volume <= 0:
        return {
            "status": "incomplete",
            "metrics": {},
            "timestamp_ms": timestamp,
            "missing_metrics": ["nonzero_volatility_or_volume_baseline"],
        }
    current_close = closes[-1]
    ma_averages = {
        period: math.fsum(closes[-period:]) / period
        for period in (20, 50, 100)
    }
    ma_distances = {
        period: abs(current_close / average - 1.0) * 100.0
        for period, average in ma_averages.items()
    }
    current_ma20 = ma_averages[20]
    prior_high = max(highs[-49:-1])
    prior_low = min(lows[-49:-1])
    range_breakout_percent = (
        (current_close / prior_high - 1.0) * 100.0 if current_close > prior_high
        else (prior_low / current_close - 1.0) * 100.0 if current_close < prior_low
        else 0.0
    )
    prior_ma20 = math.fsum(closes[-32:-12]) / 20
    ma20_direction = (
        "up" if current_ma20 > prior_ma20
        else "down" if current_ma20 < prior_ma20
        else "neutral"
    )
    total_recent_volume = math.fsum(volumes[-12:])
    if total_recent_volume <= 0:
        return {
            "status": "incomplete",
            "metrics": {},
            "timestamp_ms": timestamp,
            "missing_metrics": ["nonzero_recent_volume"],
        }
    taker_ratio = (
        math.fsum(taker_volumes[-12:]) / total_recent_volume
        if all(value is not None for value in taker_volumes[-12:]) else None
    )
    metrics = {
        "price_change_percent": (current_close / closes[-13] - 1.0) * 100.0,
        "realized_volatility_ratio": recent_rv / baseline_rv,
        "volume_ratio": recent_volume / baseline_volume,
        "moving_average_deviation_percent": max(ma_distances.values()),
        "ma20_deviation_percent": ma_distances[20],
        "ma50_deviation_percent": ma_distances[50],
        "range_breakout_percent": range_breakout_percent,
        "taker_buy_ratio": taker_ratio,
    }
    if not all(_finite(value) for value in metrics.values() if value is not None):
        return {"status": "invalid_data", "metrics": {}, "timestamp_ms": timestamp}
    return {
        "status": "success",
        "metrics": metrics,
        "direction": ma20_direction,
        "direction_method": "ma20_slope_over_1h_using_closed_5m_bars",
        "timestamp_ms": timestamp,
        "calculation_profile": "closed_5m_bars_12_48_20_ma20_50_100",
    }



def derive_three_day_quote_volume_ratio(klines, now_ms=None):
    """Score the last fully closed UTC day against the prior three full UTC days.

    The calculation runs on day 5 (or later): day 4 is the latest completed
    UTC day; days 1-3 are its three preceding completed UTC days. Each day
    contains exactly 96 closed 15m candles. The current, incomplete UTC day
    is ignored.
    """
    if not isinstance(klines, list):
        return {"status": "incomplete", "ratio": None, "missing": ["15m_klines"]}
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        return {"status": "invalid_data", "ratio": None, "reason": "invalid_now_ms"}

    day_ms = 24 * 60 * 60 * 1000
    candle_ms = 15 * 60 * 1000
    current_utc_day = (now_ms // day_ms) * day_ms
    latest_completed_day = current_utc_day - day_ms
    required_days = [latest_completed_day - offset * day_ms for offset in (3, 2, 1, 0)]
    daily_totals = {day: [] for day in required_days}

    for candle in klines:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "ratio": None}
        open_time = candle.get("open_time")
        close_time = candle.get("close_time")
        value = candle.get("quote_volume")
        if (
            isinstance(open_time, bool) or not isinstance(open_time, int)
            or isinstance(close_time, bool) or not isinstance(close_time, int)
            or open_time < 0 or close_time < open_time
        ):
            return {"status": "invalid_data", "ratio": None, "reason": "invalid_candle_timestamp"}
        if not _finite(value) or value < 0:
            return {"status": "incomplete", "ratio": None, "missing": ["quote_volume"]}
        utc_day = (open_time // day_ms) * day_ms
        if utc_day in daily_totals:
            if open_time % candle_ms != 0 or close_time < open_time + candle_ms - 1:
                return {"status": "invalid_data", "ratio": None, "reason": "invalid_15m_candle_boundary"}
            daily_totals[utc_day].append((open_time, float(value)))

    totals = []
    for day in required_days:
        rows = sorted(daily_totals[day])
        expected_opens = [day + index * candle_ms for index in range(96)]
        if len(rows) != 96 or [row[0] for row in rows] != expected_opens:
            return {
                "status": "incomplete",
                "ratio": None,
                "missing": ["complete_utc_day_15m_klines"],
                "incomplete_utc_day_ms": day,
                "observed_candle_count": len(rows),
            }
        totals.append(math.fsum(row[1] for row in rows))

    baseline_days = totals[:3]
    target_day = totals[3]
    baseline = math.fsum(baseline_days) / 3.0
    if baseline <= 0:
        return {"status": "incomplete", "ratio": None, "missing": ["nonzero_three_day_quote_baseline"]}
    ratio = target_day / baseline
    if not math.isfinite(ratio):
        return {"status": "invalid_data", "ratio": None}
    score = 0.0 if ratio <= 1.0 else (
        19.0 if ratio >= 3.0 else 19.0 * (ratio - 1.0) / 2.0
    )
    return {
        "status": "success",
        "ratio": ratio,
        "score": round(score, 2),
        "current_day_quote_usdt": target_day,
        "three_day_average_quote_usdt": baseline,
        "prior_three_day_quote_usdt": baseline_days,
        "comparison_day_utc_ms": latest_completed_day,
        "data_period_end_ms": latest_completed_day + day_ms - 1,
        "window_close_time_ms": now_ms,
        "historical_day_count": 3,
        "candles_per_day": 96,
        "candle_interval": "15m",
    }


CRITICAL_METRIC_SOURCES = {
    "price_change_percent": "price_volume",
    "volume_ratio": "price_volume",
    "open_interest_change_percent": "open_interest",
    "order_book_depth_change_percent": "order_book",
    "spread_change_percent": "order_book",
    "three_day_quote_volume_ratio": "quote_volume_3d",
}
NONCRITICAL_METRIC_SOURCES = {
    "relative_strength_percent": "price_volume",
    "taker_buy_ratio": "price_volume",
    "realized_volatility_ratio": "price_volume",
    "range_breakout_percent": "price_volume",
    "ma20_deviation_percent": "price_volume",
    "ma50_deviation_percent": "price_volume",
}
SOURCE_ROOTS = {
    "price_volume": "kline_5m",
    "quote_volume_3d": "kline_15m",
    "open_interest": "open_interest",
    "order_book": "order_book",
}
QUALITY_FLAG_DEDUCTIONS = {
    "non_core_delay": 2,
    "multiple_non_core_delays": 5,
    "market_anomaly": 15,
    "trade_kline_mismatch": 20,
    "source_unverified": 20,
}


def _ma_distance_score(distance):
    if distance <= 0.5:
        return 10.0
    if distance <= 1.0:
        return 8.0
    if distance <= 2.0:
        return 6.0
    if distance <= 3.0:
        return 4.0
    if distance <= 5.0:
        return 2.0
    return 0.0


def _overall_grade(score):
    if score >= 90:
        return "S"
    if score >= 80:
        return "A"
    if score >= 70:
        return "B"
    if score >= 60:
        return "C"
    return "D"


def _data_quality_result(
    missing_metrics, invalid_metrics, missing_timestamps,
    invalid_timestamps, stale_sources, future_sources, quality_flags=None,
):
    """Apply distinct data-quality issues once; critical sources fail ranking closed."""
    critical_sources = {
        SOURCE_ROOTS.get(CRITICAL_METRIC_SOURCES[key], CRITICAL_METRIC_SOURCES[key])
        for key in set(missing_metrics) | set(invalid_metrics)
        if key in CRITICAL_METRIC_SOURCES
    }
    critical_sources.update(SOURCE_ROOTS.get(source, source) for source in missing_timestamps)
    critical_sources.update(SOURCE_ROOTS.get(source, source) for source in invalid_timestamps)
    critical_sources.update(SOURCE_ROOTS.get(source, source) for source in stale_sources)
    critical_sources.update(SOURCE_ROOTS.get(source, source) for source in future_sources)

    noncritical_issues = {
        key for key in (set(missing_metrics) | set(invalid_metrics))
        if key not in CRITICAL_METRIC_SOURCES
        and SOURCE_ROOTS.get(NONCRITICAL_METRIC_SOURCES.get(key), NONCRITICAL_METRIC_SOURCES.get(key)) not in critical_sources
    }
    deductions = {}
    issues = []

    source_anomaly = bool(set(stale_sources) | set(future_sources) | set(invalid_timestamps))
    critical_invalid = any(
        key in CRITICAL_METRIC_SOURCES for key in invalid_metrics
    )
    if source_anomaly or critical_invalid:
        deductions["critical_source_anomaly"] = 15
        issues.append("critical_source_anomaly")
    elif critical_sources:
        amount = 8 if len(critical_sources) == 1 else 12
        deductions["critical_metric_missing"] = amount
        issues.append("critical_metric_missing")

    if noncritical_issues:
        amount = 3 if len(noncritical_issues) == 1 else 5
        deductions["noncritical_metric_incomplete"] = amount
        issues.append("noncritical_metric_incomplete")

    flags = {}
    if isinstance(quality_flags, dict):
        flags = quality_flags
    elif isinstance(quality_flags, (list, tuple, set)):
        flags = {flag: None for flag in quality_flags if isinstance(flag, str)}

    severe_flags = {
        "market_anomaly", "trade_kline_mismatch",
        "source_unverified", "suspected_manipulation",
    }
    if severe_flags & set(flags):
        # A specific severe finding supersedes the generic missing/stale-source
        # deduction when both describe the same underlying source problem.
        deductions.pop("critical_source_anomaly", None)
        deductions.pop("critical_metric_missing", None)
        issues = [
            issue for issue in issues
            if issue not in {"critical_source_anomaly", "critical_metric_missing"}
        ]
    for flag in sorted(set(flags)):
        if flag == "non_core_delay" and noncritical_issues:
            # The incomplete-metric deduction is already the stronger single-issue rule.
            continue
        if flag == "multiple_non_core_delays" and noncritical_issues:
            deductions["noncritical_metric_incomplete"] = max(
                deductions.get("noncritical_metric_incomplete", 0), 5
            )
            continue
        if flag == "suspected_manipulation":
            supplied = flags[flag]
            amount = supplied if _finite(supplied) else 20
            amount = min(30, max(20, float(amount)))
        elif flag in QUALITY_FLAG_DEDUCTIONS:
            amount = QUALITY_FLAG_DEDUCTIONS[flag]
        else:
            continue
        # A detected source anomaly and its missing fields are one root cause.
        if flag == "market_anomaly" and "critical_source_anomaly" in deductions:
            continue
        deductions[flag] = amount
        issues.append(flag)

    deduction = min(30, sum(deductions.values()))
    ranking_eligible = not critical_sources and not any(
        flag in severe_flags for flag in flags
    )
    if not ranking_eligible:
        grade = "D"
    elif deduction == 0:
        grade = "A"
    elif deduction <= 3:
        grade = "B"
    else:
        grade = "C"
    return {
        "data_quality_deduction": deduction,
        "data_quality_grade": grade,
        "ranking_eligible": ranking_eligible,
        "data_quality_issues": issues,
    }


def score_altcoin_anomaly_v2(
    metrics, timestamps_ms=None, now_ms=None, quality_flags=None,
):
    """Score the eight-factor V2.2 model and apply separate data-quality deductions."""
    if not isinstance(metrics, dict):
        raise ValueError("metrics必须是字典")
    if quality_flags is not None and not isinstance(quality_flags, (dict, list, tuple, set)):
        raise ValueError("quality_flags必须是字典或字符串集合")
    if isinstance(quality_flags, dict) and not all(isinstance(key, str) for key in quality_flags):
        raise ValueError("quality_flags键必须是字符串")
    if isinstance(quality_flags, (list, tuple, set)) and not all(
        isinstance(flag, str) for flag in quality_flags
    ):
        raise ValueError("quality_flags必须只包含字符串")

    missing = [
        key for key in REQUIRED_METRICS
        if key not in metrics or metrics[key] is None
    ]
    invalid = [key for key in REQUIRED_METRICS if key in metrics and metrics[key] is not None and not _finite(metrics[key])]
    missing_timestamps = [
        key for key in REQUIRED_TIMESTAMP_SOURCES
        if not isinstance(timestamps_ms, dict) or timestamps_ms.get(key) is None
    ]
    invalid_timestamps = [
        key for key in REQUIRED_TIMESTAMP_SOURCES
        if isinstance(timestamps_ms, dict)
        and timestamps_ms.get(key) is not None
        and (
            isinstance(timestamps_ms.get(key), bool)
            or not isinstance(timestamps_ms.get(key), int)
            or timestamps_ms[key] <= 0
        )
    ]

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    stale, future = [], []
    if isinstance(timestamps_ms, dict):
        for source in REQUIRED_TIMESTAMP_SOURCES:
            observed = timestamps_ms.get(source)
            if source in missing_timestamps or source in invalid_timestamps:
                continue
            if observed > now_ms + 60_000:
                future.append(source)
            elif now_ms - observed > MAX_AGE_MS[source]:
                stale.append(source)

    invalid_ranges = {
        "volume_ratio": lambda value: value < 0,
        "volume_change_ratio": lambda value: value < 0,
        "taker_buy_ratio": lambda value: value < 0 or value > 1,
        "realized_volatility_ratio": lambda value: value < 0,
        "three_day_quote_volume_ratio": lambda value: value < 0,
        "order_book_depth_change_percent": lambda value: value < -100,
        "spread_change_percent": lambda value: value < -100,
        "ma20_deviation_percent": lambda value: value < 0,
        "ma50_deviation_percent": lambda value: value < 0,
        "range_breakout_percent": lambda value: value < 0,
    }
    for key, invalid_check in invalid_ranges.items():
        if key in metrics and _finite(metrics[key]) and invalid_check(metrics[key]):
            invalid.append(key)
    invalid = sorted(set(invalid))
    missing = sorted(set(missing) - set(invalid))

    quality = _data_quality_result(
        missing, invalid, missing_timestamps, invalid_timestamps,
        stale, future, quality_flags,
    )
    critical_invalid = any(key in CRITICAL_METRIC_SOURCES for key in invalid)
    critical_missing = any(key in CRITICAL_METRIC_SOURCES for key in missing)
    quality_flag_set = set(quality_flags or ())
    severe_quality_flag = bool(quality_flag_set & {
        "market_anomaly", "trade_kline_mismatch",
        "source_unverified", "suspected_manipulation",
    })
    critical_block = (
        critical_missing or critical_invalid or missing_timestamps
        or invalid_timestamps or stale or future or severe_quality_flag
    )
    if critical_block:
        status = (
            "stale_data" if stale or future
            else "invalid_data" if critical_invalid or invalid_timestamps or severe_quality_flag
            else "incomplete"
        )
        return {
            "status": status, "model_version": "2.2",
            "anomaly_score": None, "raw_score": None, "final_score": None,
            "score_components": {key: None for key in WEIGHTS},
            "missing_metrics": missing, "invalid_metrics": invalid,
            "missing_timestamps": missing_timestamps,
            "invalid_timestamps": invalid_timestamps,
            "stale_sources": stale, "future_sources": future,
            "direction": "unknown", "short_executable": False,
            "research_only": True, **quality,
        }

    m = {key: float(metrics[key]) for key in REQUIRED_METRICS if key in metrics and key not in invalid and _finite(metrics[key])}
    def value(key):
        return m.get(key, 0.0)

    volume_score = (
        7.0 * min(1.0, max(0.0, value("volume_ratio") - 1.0) / 4.0)
        + 7.0 * min(1.0, max(0.0, value("volume_change_ratio") - 1.0) / 4.0)
    )
    price_strength_score = (
        5.0 * _clamp_ratio(value("price_change_percent"), 20.0)
        + 5.0 * _clamp_ratio(value("relative_strength_percent"), 10.0)
    )
    oi_score = 12.0 * _clamp_ratio(value("open_interest_change_percent"), 20.0)
    taker_score = 13.0 * min(1.0, abs(value("taker_buy_ratio") - 0.5) / 0.25)
    book_score = (
        5.0 * _clamp_ratio(value("order_book_depth_change_percent"), 50.0)
        + 5.0 * _clamp_ratio(value("spread_change_percent"), 100.0)
    )
    volatility_breakout_score = (
        6.0 * min(1.0, max(0.0, value("realized_volatility_ratio") - 1.0) / 2.0)
        + 6.0 * _clamp_ratio(value("range_breakout_percent"), 3.0)
    )
    ma_score = (
        _ma_distance_score(value("ma20_deviation_percent"))
        + _ma_distance_score(value("ma50_deviation_percent"))
    ) / 2.0
    quote_ratio = value("three_day_quote_volume_ratio")
    quote_score = 0.0 if quote_ratio <= 1.0 else (
        19.0 if quote_ratio >= 3.0 else 19.0 * (quote_ratio - 1.0) / 2.0
    )

    components = {
        "volume_anomaly": round(volume_score, 2),
        "price_relative_strength": round(price_strength_score, 2),
        "open_interest_change": round(oi_score, 2),
        "taker_flow": round(taker_score, 2),
        "order_book_depth_spread": round(book_score, 2),
        "volatility_breakout": round(volatility_breakout_score, 2),
        "ma_deviation": round(ma_score, 2),
        "three_day_quote_volume_expansion": round(quote_score, 2),
    }
    raw_score = round(math.fsum(components.values()), 2)
    final_score = round(max(0.0, raw_score - quality["data_quality_deduction"]), 2)
    return {
        "status": "success", "model_version": "2.2",
        "anomaly_score": final_score, "raw_score": raw_score,
        "final_score": final_score, "overall_grade": _overall_grade(final_score),
        "score_components": components, "direction": "unknown",
        "factor_metrics": {key: m[key] for key in m},
        "source_timestamps_ms": {
            key: timestamps_ms[key] for key in REQUIRED_TIMESTAMP_SOURCES
        },
        "missing_metrics": missing, "invalid_metrics": invalid,
        "short_executable": False, "research_only": True,
        "threshold_profile": "v2.2_initial_calibration", **quality,
    }
