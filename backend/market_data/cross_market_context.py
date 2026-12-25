"""Synchronized crypto/equity return comparison; research-only, never a trade signal."""
from __future__ import annotations

import math


def _series_map(rows, label):
    if not isinstance(rows, (list, tuple)):
        raise ValueError(f"{label}必须是K线列表")
    result = {}
    previous = None
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError(f"{label}K线必须是对象")
        timestamp = row.get("timestamp", row.get("open_time"))
        close = row.get("close")
        if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp <= 0:
            raise ValueError(f"{label}时间戳无效")
        if isinstance(close, bool) or not isinstance(close, (int, float)):
            raise ValueError(f"{label}收盘价无效")
        close = float(close)
        if not math.isfinite(close) or close <= 0:
            raise ValueError(f"{label}收盘价无效")
        if previous is not None and timestamp <= previous:
            raise ValueError(f"{label}K线时间重复或倒退")
        result[timestamp] = close
        previous = timestamp
    return result


def _pearson(left, right):
    count = len(left)
    mean_left = sum(left) / count
    mean_right = sum(right) / count
    centered_left = [value - mean_left for value in left]
    centered_right = [value - mean_right for value in right]
    variance_left = sum(value * value for value in centered_left)
    variance_right = sum(value * value for value in centered_right)
    if variance_left <= 0 or variance_right <= 0:
        return None
    covariance = sum(a * b for a, b in zip(centered_left, centered_right))
    value = covariance / math.sqrt(variance_left * variance_right)
    return max(-1.0, min(1.0, value))


def compare_synchronized_markets(
    crypto_bars,
    equity_bars,
    *,
    window=60,
    minimum_observations=20,
    max_timestamp_skew_ms=0,
):
    """Compare exact-time aligned close-to-close log returns.

    No forward-fill, interpolation, or cross-session carry is performed. Because
    US equities close while crypto trades continuously, non-overlapping bars are
    excluded. Output is explicitly research-only and does not infer fund flows.
    """
    if isinstance(window, bool) or not isinstance(window, int) or not 2 <= window <= 1000:
        raise ValueError("window必须是2到1000之间的整数")
    if (isinstance(minimum_observations, bool) or not isinstance(minimum_observations, int)
            or not 3 <= minimum_observations <= window):
        raise ValueError("minimum_observations必须在3到window之间")
    if isinstance(max_timestamp_skew_ms, bool) or not isinstance(max_timestamp_skew_ms, int) or max_timestamp_skew_ms < 0:
        raise ValueError("max_timestamp_skew_ms必须是非负整数")
    crypto = _series_map(crypto_bars, "加密市场")
    equity = _series_map(equity_bars, "美股市场")
    if len(crypto) < 2 or len(equity) < 2:
        return {
            "status": "insufficient_data", "reason": "两个市场都至少需要两根有效K线",
            "research_only": True, "capital_flow_inference": False,
        }
    crypto_returns = {
        timestamp: math.log(price / crypto[previous])
        for previous, timestamp, price in zip(
            list(crypto.keys())[:-1], list(crypto.keys())[1:], list(crypto.values())[1:]
        )
    }
    equity_returns = {
        timestamp: math.log(price / equity[previous])
        for previous, timestamp, price in zip(
            list(equity.keys())[:-1], list(equity.keys())[1:], list(equity.values())[1:]
        )
    }
    common = sorted(set(crypto_returns) & set(equity_returns))[-window:]
    if len(common) < minimum_observations:
        return {
            "status": "insufficient_data",
            "reason": "两个市场同一UTC时间戳的重叠收益样本不足；不进行补值",
            "matched_observations": len(common),
            "research_only": True, "capital_flow_inference": False,
        }
    left = [crypto_returns[timestamp] for timestamp in common]
    right = [equity_returns[timestamp] for timestamp in common]
    correlation = _pearson(left, right)
    crypto_vol = math.sqrt(sum(value * value for value in left) / len(left))
    equity_vol = math.sqrt(sum(value * value for value in right) / len(right))
    latest_skew = abs(common[-1] - common[-2]) if len(common) > 1 else 0
    if correlation is None:
        status, regime = "insufficient_data", "zero_variance"
    else:
        status = "ok"
        regime = (
            "positive_correlation" if correlation >= 0.5 else
            "negative_correlation" if correlation <= -0.5 else
            "weak_or_mixed"
        )
    return {
        "status": status,
        "regime": regime,
        "matched_observations": len(common),
        "start_timestamp_ms": common[0],
        "end_timestamp_ms": common[-1],
        "latest_sample_gap_ms": latest_skew,
        "return_correlation": correlation,
        "crypto_realized_volatility": crypto_vol,
        "equity_realized_volatility": equity_vol,
        "research_only": True,
        "capital_flow_inference": False,
        "limitations": [
            "相关性不代表因果关系，也不能证明资金从一个市场流向另一个市场",
            "仅比较两个市场同时有收盘K线的时间点；美股休市时段被排除",
            "必须先统一K线周期、时间戳语义和数据源覆盖范围",
        ],
    }
