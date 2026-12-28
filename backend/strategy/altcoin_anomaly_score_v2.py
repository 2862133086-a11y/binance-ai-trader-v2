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

    Requires 100 closed candles with Binance taker-buy base volume. All
    calculations use closed-candle records from the normalized Kline provider.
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
    if any(value is None for value in taker_volumes[-12:]):
        return {
            "status": "incomplete",
            "metrics": {},
            "timestamp_ms": timestamp,
            "missing_metrics": ["taker_buy_base_volume"],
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
    taker_ratio = math.fsum(taker_volumes[-12:]) / total_recent_volume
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
    if not all(_finite(value) for value in metrics.values()):
        return {"status": "invalid_data", "metrics": {}, "timestamp_ms": timestamp}
    return {
        "status": "success",
        "metrics": metrics,
        "direction": ma20_direction,
        "direction_method": "ma20_slope_over_1h_using_closed_5m_bars",
        "timestamp_ms": timestamp,
        "calculation_profile": "closed_5m_bars_12_48_20_ma20_50_100",
    }



def derive_three_day_quote_volume_ratio(klines):
    """Compare the latest closed 1h quote volume with the same UTC hour on 3 prior days.

    Input must contain at least 876 consecutive closed 5m candles. Binance
    quote_volume is USDT notional (quote asset volume), never base-asset volume.
    """
    if not isinstance(klines, list) or len(klines) < 876:
        return {"status": "incomplete", "ratio": None, "missing": ["876_closed_5m_klines"]}
    candles = klines[-876:]
    quote_values = []
    close_times = []
    for candle in candles:
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "ratio": None}
        value = candle.get("quote_volume")
        close_time = candle.get("close_time")
        if not _finite(value) or value < 0:
            return {"status": "incomplete", "ratio": None, "missing": ["quote_volume"]}
        if isinstance(close_time, bool) or not isinstance(close_time, int) or close_time <= 0:
            return {"status": "invalid_data", "ratio": None}
        quote_values.append(float(value))
        close_times.append(close_time)
    expected_step = 5 * 60 * 1000
    if any(
        close_times[index] - close_times[index - 1] != expected_step
        for index in range(1, len(close_times))
    ):
        return {"status": "invalid_data", "ratio": None, "reason": "nonconsecutive_5m_candles"}
    current_window = math.fsum(quote_values[-12:])
    historical_windows = [
        math.fsum(quote_values[-300:-288]),
        math.fsum(quote_values[-588:-576]),
        math.fsum(quote_values[-876:-864]),
    ]
    baseline = math.fsum(historical_windows) / 3.0
    if baseline <= 0:
        return {"status": "incomplete", "ratio": None, "missing": ["nonzero_three_day_quote_baseline"]}
    ratio = current_window / baseline
    if not math.isfinite(ratio):
        return {"status": "invalid_data", "ratio": None}
    return {
        "status": "success",
        "ratio": ratio,
        "current_window_quote_usdt": current_window,
        "three_day_same_window_average_usdt": baseline,
        "window_close_time_ms": close_times[-1],
        "historical_window_count": 3,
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


def score_altcoin_anomaly_v2(metrics, timestamps_ms=None, now_ms=None):
    """Score the confirmed eight-factor V2.2 model; missing data fails closed."""
    if not isinstance(metrics, dict):
        raise ValueError("metrics必须是字典")

    missing = [key for key in REQUIRED_METRICS if key not in metrics or metrics[key] is None]
    missing_timestamps = [
        key for key in REQUIRED_TIMESTAMP_SOURCES
        if not isinstance(timestamps_ms, dict) or timestamps_ms.get(key) is None
    ]
    components = {key: None for key in WEIGHTS}
    if missing or missing_timestamps:
        return {
            "status": "incomplete", "model_version": "2.2",
            "anomaly_score": None, "score_components": components,
            "missing_metrics": missing, "missing_timestamps": missing_timestamps,
            "direction": "unknown", "short_executable": False, "research_only": True,
        }

    invalid = [key for key in REQUIRED_METRICS if not _finite(metrics[key])]
    invalid_timestamps = [
        key for key in REQUIRED_TIMESTAMP_SOURCES
        if isinstance(timestamps_ms.get(key), bool)
        or not isinstance(timestamps_ms.get(key), int)
        or timestamps_ms[key] <= 0
    ]
    if invalid or invalid_timestamps:
        return {
            "status": "invalid_data", "model_version": "2.2",
            "anomaly_score": None, "score_components": components,
            "invalid_metrics": invalid, "invalid_timestamps": invalid_timestamps,
            "direction": "unknown", "short_executable": False, "research_only": True,
        }

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    stale, future = [], []
    for source in REQUIRED_TIMESTAMP_SOURCES:
        observed = timestamps_ms[source]
        if observed > now_ms + 60_000:
            future.append(source)
        elif now_ms - observed > MAX_AGE_MS[source]:
            stale.append(source)
    if stale or future:
        return {
            "status": "stale_data", "model_version": "2.2",
            "anomaly_score": None, "score_components": components,
            "stale_sources": stale, "future_sources": future,
            "direction": "unknown", "short_executable": False, "research_only": True,
        }

    m = {key: float(metrics[key]) for key in REQUIRED_METRICS}
    if (
        m["volume_ratio"] < 0 or m["volume_change_ratio"] < 0
        or m["taker_buy_ratio"] < 0 or m["taker_buy_ratio"] > 1
        or m["realized_volatility_ratio"] < 0
        or m["three_day_quote_volume_ratio"] < 0
        or m["order_book_depth_change_percent"] < -100
        or m["spread_change_percent"] < -100
        or m["ma20_deviation_percent"] < 0 or m["ma50_deviation_percent"] < 0
        or m["range_breakout_percent"] < 0
    ):
        return {
            "status": "invalid_data", "model_version": "2.2",
            "anomaly_score": None, "score_components": components,
            "invalid_metrics": ["metric_out_of_range"],
            "direction": "unknown", "short_executable": False, "research_only": True,
        }

    # Each sub-factor is independently capped at its documented weight.
    volume_score = (
        7.0 * min(1.0, max(0.0, m["volume_ratio"] - 1.0) / 4.0)
        + 7.0 * min(1.0, max(0.0, m["volume_change_ratio"] - 1.0) / 4.0)
    )
    price_strength_score = (
        5.0 * _clamp_ratio(m["price_change_percent"], 20.0)
        + 5.0 * _clamp_ratio(m["relative_strength_percent"], 10.0)
    )
    oi_score = 12.0 * _clamp_ratio(m["open_interest_change_percent"], 20.0)
    taker_score = 13.0 * min(1.0, abs(m["taker_buy_ratio"] - 0.5) / 0.25)
    book_score = (
        5.0 * _clamp_ratio(m["order_book_depth_change_percent"], 50.0)
        + 5.0 * _clamp_ratio(m["spread_change_percent"], 100.0)
    )
    volatility_breakout_score = (
        6.0 * min(1.0, max(0.0, m["realized_volatility_ratio"] - 1.0) / 2.0)
        + 6.0 * _clamp_ratio(m["range_breakout_percent"], 3.0)
    )
    ma_score = (
        _ma_distance_score(m["ma20_deviation_percent"])
        + _ma_distance_score(m["ma50_deviation_percent"])
    ) / 2.0
    quote_ratio = m["three_day_quote_volume_ratio"]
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
    score = round(math.fsum(components.values()), 2)
    return {
        "status": "success", "model_version": "2.2",
        "anomaly_score": min(100.0, max(0.0, score)),
        "score_components": components, "direction": "unknown",
        "factor_metrics": {
            key: m[key] for key in REQUIRED_METRICS
        },
        "source_timestamps_ms": {key: timestamps_ms[key] for key in REQUIRED_TIMESTAMP_SOURCES},
        "short_executable": False, "research_only": True,
        "threshold_profile": "v2.2_initial_calibration",
    }
