"""Versioned 100-point altcoin anomaly-strength scoring (research-only)."""
from __future__ import annotations

import math
import statistics
import time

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
REQUIRED_TIMESTAMP_SOURCES = (
    "price_volume",
    "open_interest",
    "funding",
    "crowding",
    "order_book",
)
MAX_AGE_MS = {
    "price_volume": 10 * 60 * 1000,
    "open_interest": 15 * 60 * 1000,
    "funding": 24 * 60 * 60 * 1000,
    "crowding": 15 * 60 * 1000,
    "order_book": 90 * 1000,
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
    closes, volumes, taker_volumes = [], [], []
    for index, candle in enumerate(candles):
        if not isinstance(candle, dict):
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        close = candle.get("close")
        volume = candle.get("volume")
        taker = candle.get("taker_buy_base_volume")
        if not _finite(close) or not _finite(volume) or close <= 0 or volume < 0:
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        if taker is not None and (
            not _finite(taker) or taker < 0 or taker > volume
        ):
            return {"status": "invalid_data", "metrics": {}, "timestamp_ms": None}
        closes.append(float(close))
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
        "moving_average_deviation_percent": max(ma_distances.values()),\n        "ma20_deviation_percent": ma_distances[20],\n        "ma50_deviation_percent": ma_distances[50],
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


def score_altcoin_anomaly_v2(metrics, timestamps_ms=None, now_ms=None):
    """Return a fresh-data-only 0-100 research score, direction and components.

    Percent fields are percentage points (3 means 3%); funding_rate is a
    decimal rate (0.0001 means 0.01%); taker_buy_ratio is in [0, 1].
    """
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
            "status": "incomplete",
            "anomaly_score": None,
            "score_components": components,
            "missing_metrics": missing,
            "missing_timestamps": missing_timestamps,
            "direction": "unknown",
            "short_executable": False,
            "research_only": True,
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
            "status": "invalid_data",
            "anomaly_score": None,
            "score_components": components,
            "invalid_metrics": invalid,
            "invalid_timestamps": invalid_timestamps,
            "direction": "unknown",
            "short_executable": False,
            "research_only": True,
        }

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    stale = []
    future = []
    for source in REQUIRED_TIMESTAMP_SOURCES:
        observed = timestamps_ms[source]
        if observed > now_ms + 60_000:
            future.append(source)
        elif now_ms - observed > MAX_AGE_MS[source]:
            stale.append(source)
    if stale or future:
        return {
            "status": "stale_data",
            "anomaly_score": None,
            "score_components": components,
            "stale_sources": stale,
            "future_sources": future,
            "direction": "unknown",
            "short_executable": False,
            "research_only": True,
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
            "research_only": True,
        }

    # Initial calibration profile; not yet empirically validated.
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
        "source_timestamps_ms": {
            key: timestamps_ms[key] for key in REQUIRED_TIMESTAMP_SOURCES
        },
        "short_executable": False,
        "research_only": True,
        "threshold_profile": "initial_v1",
    }
