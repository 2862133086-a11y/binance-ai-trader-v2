"""Validated 15m market-data derivations for the isolated V3.0 scorer.

No network calls or order execution. All timestamps are UTC milliseconds.
"""
from __future__ import annotations

import math
import statistics
import time

INTERVAL_MS = 15 * 60 * 1000
UTC_DAY_MS = 24 * 60 * 60 * 1000


def _finite(value):
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _validate_candle(candle, expected_open_time, now_ms):
    if not isinstance(candle, dict):
        raise ValueError("K线必须是字典")
    open_time = candle.get("open_time")
    close_time = candle.get("close_time")
    if (
        isinstance(open_time, bool) or not isinstance(open_time, int)
        or isinstance(close_time, bool) or not isinstance(close_time, int)
        or open_time != expected_open_time
        or open_time % INTERVAL_MS != 0
        or close_time != open_time + INTERVAL_MS - 1
        or close_time >= now_ms
    ):
        raise ValueError("15m K线时间戳、周期边界或收盘状态无效")
    quote_volume = candle.get("quote_volume")
    if not _finite(quote_volume) or quote_volume < 0:
        raise ValueError("15m quote_volume缺失或无效")
    taker_quote = candle.get("taker_buy_quote_volume")
    if taker_quote is not None and (
        not _finite(taker_quote) or taker_quote < 0 or taker_quote > quote_volume
    ):
        raise ValueError("15m taker_buy_quote_volume缺失或无效")
    return float(quote_volume), (float(taker_quote) if taker_quote is not None else None)


def derive_same_utc_slot_quote_volume_ratio(klines, now_ms=None):
    """Compare the latest closed 15m slot with the same UTC slot on prior 3 days."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    if not isinstance(klines, list):
        return {"status": "incomplete", "ratio": None, "missing": ["15m_klines"]}

    current_open = (now_ms // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS
    expected = [current_open - day * UTC_DAY_MS for day in range(4)]
    by_open = {}
    for candle in klines:
        if not isinstance(candle, dict):
            continue
        open_time = candle.get("open_time")
        if isinstance(open_time, int) and not isinstance(open_time, bool):
            if open_time in expected:
                if open_time in by_open:
                    return {"status": "invalid_data", "ratio": None, "reason": "目标UTC时段存在重复K线"}
                by_open[open_time] = candle

    missing = [timestamp for timestamp in expected if timestamp not in by_open]
    if missing:
        return {
            "status": "incomplete",
            "ratio": None,
            "missing_open_times": missing,
            "missing": ["current_or_prior_three_same_utc_15m_slots"],
        }

    volumes = []
    for timestamp in expected:
        quote_volume, _ = _validate_candle(by_open[timestamp], timestamp, now_ms)
        volumes.append(quote_volume)
    current_volume = volumes[0]
    prior = volumes[1:]
    baseline = statistics.fmean(prior)
    if not math.isfinite(baseline) or baseline <= 0:
        return {"status": "incomplete", "ratio": None, "reason": "前三日相同时段成交额基准为零或无效"}

    ratio = current_volume / baseline
    if not math.isfinite(ratio):
        return {"status": "invalid_data", "ratio": None, "reason": "成交额放大倍数无效"}
    return {
        "status": "success",
        "ratio": ratio,
        "metrics": {"same_utc_slot_quote_volume_ratio": ratio},
        "current_slot_quote_volume_usdt": current_volume,
        "prior_three_slot_quote_volume_usdt": prior,
        "prior_three_slot_average_quote_volume_usdt": baseline,
        "current_slot_open_time_utc_ms": current_open,
        "historical_slot_open_times_utc_ms": expected[1:],
        "interval": "15m",
        "comparison": "same_utc_slot_previous_three_calendar_days",
    }


def derive_taker_flow_metrics(klines, now_ms=None):
    """Derive current 15m taker flow and 20-bar volume baseline from 21 closed bars."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms无效")
    if not isinstance(klines, list):
        return {"status": "incomplete", "metrics": None, "missing": ["15m_klines"]}

    closed = []
    seen = set()
    for candle in klines:
        if not isinstance(candle, dict):
            continue
        open_time = candle.get("open_time")
        close_time = candle.get("close_time")
        if (
            isinstance(open_time, bool) or not isinstance(open_time, int)
            or isinstance(close_time, bool) or not isinstance(close_time, int)
        ):
            continue
        if close_time < now_ms:
            if open_time in seen:
                return {"status": "invalid_data", "metrics": None, "reason": "15m K线存在重复开盘时间"}
            seen.add(open_time)
            closed.append(candle)

    closed.sort(key=lambda item: item["open_time"])
    if len(closed) < 21:
        return {"status": "incomplete", "metrics": None, "missing": ["at_least_21_closed_15m_klines"]}
    selected = closed[-21:]
    expected_latest_open = (now_ms // INTERVAL_MS) * INTERVAL_MS - INTERVAL_MS
    if selected[-1]["open_time"] != expected_latest_open:
        return {"status": "incomplete", "metrics": None, "reason": "最新15m K线缺失或数据已陈旧"}
    for previous, current in zip(selected, selected[1:]):
        if current["open_time"] - previous["open_time"] != INTERVAL_MS:
            return {"status": "incomplete", "metrics": None, "reason": "最近21根15m K线存在缺口"}

    parsed = []
    for candle in selected:
        quote_volume, taker_quote = _validate_candle(candle, candle["open_time"], now_ms)
        if taker_quote is None:
            return {"status": "incomplete", "metrics": None, "missing": ["taker_buy_quote_volume"]}
        parsed.append((quote_volume, taker_quote))

    baseline_volumes = [item[0] for item in parsed[:-1]]
    baseline = statistics.median(baseline_volumes)
    current_quote, current_taker_buy_quote = parsed[-1]
    if baseline <= 0 or current_quote <= 0 or any(item[0] <= 0 for item in parsed[-4:]):
        return {"status": "incomplete", "metrics": None, "reason": "成交额基准、当前成交额或最近四根K线成交额为零"}
    if current_taker_buy_quote > current_quote:
        return {"status": "invalid_data", "metrics": None, "reason": "主动买入成交额超过总成交额"}

    net_flows = [2.0 * taker - quote for quote, taker in parsed]
    current_net_flow = net_flows[-1]
    return {
        "status": "success",
        "metrics": {
            "taker_buy_ratio": current_taker_buy_quote / current_quote,
            "taker_net_flow_quote_usdt": current_net_flow,
            "baseline_quote_volume_median_usdt": baseline,
            "quote_volume_vs_median_ratio": current_quote / baseline,
            "taker_buy_ratio_last_4": [taker / quote for quote, taker in parsed[-4:]],
        },
        "current_quote_volume_usdt": current_quote,
        "current_taker_buy_quote_volume_usdt": current_taker_buy_quote,
        "baseline_candle_count": 20,
        "closed_candle_count": 21,
        "interval": "15m",
        "timestamp_ms": selected[-1]["close_time"],
        "latest_candle_open_time_utc_ms": selected[-1]["open_time"],
    }
