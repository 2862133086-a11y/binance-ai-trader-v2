"""流动性扫单/假突破研究标签测试。"""

import pytest

from backend.strategy.liquidity_sweep import analyze_liquidity_sweep


def history_with_sweep(kind):
    highs = [102, 104, 106, 108, 110, 108, 106, 105, 104]
    lows = [98, 97, 96, 95, 96, 97, 98, 99, 100]
    rows = []
    for index, (high, low) in enumerate(zip(highs, lows)):
        close = (high + low) / 2
        rows.append({
            "open": close, "high": high, "low": low,
            "close": close, "volume": 1000,
        })
    if kind == "bearish":
        rows.append({
            "open": 109, "high": 112, "low": 108,
            "close": 109, "volume": 2000,
        })
    else:
        rows.append({
            "open": 96, "high": 97, "low": 94,
            "close": 96, "volume": 2000,
        })
    return rows


def test_detects_bearish_liquidity_sweep_using_confirmed_swing_high():
    result = analyze_liquidity_sweep(
        history_with_sweep("bearish"),
        left=1, right=1, volume_period=5,
    )
    assert result["signal"] == "bearish_sweep"
    assert result["swept_swing_high"]["confirmed_at"] < 9
    assert result["lookahead_safe"] is True
    assert result["executable_signal"] is False


def test_detects_bullish_liquidity_sweep_using_confirmed_swing_low():
    result = analyze_liquidity_sweep(
        history_with_sweep("bullish"),
        left=1, right=1, volume_period=5,
    )
    assert result["signal"] == "bullish_sweep"
    assert result["swept_swing_low"]["confirmed_at"] < 9


def test_liquidity_sweep_warms_up_and_rejects_invalid_parameters():
    assert analyze_liquidity_sweep([])["status"] == "warmup"
    with pytest.raises(ValueError, match="min_wick_ratio"):
        analyze_liquidity_sweep(
            history_with_sweep("bearish"), min_wick_ratio=0,
        )



def test_detects_equal_high_liquidity_cluster_sweep():
    highs = [109, 110, 108, 109, 110.05, 108, 107]
    lows = [107, 108, 106, 107, 108, 106, 105]
    rows = []
    for high, low in zip(highs, lows):
        middle = (high + low) / 2
        rows.append({
            "open": middle, "high": high, "low": low,
            "close": middle, "volume": 1000,
        })
    rows.append({
        "open": 109.8, "high": 111, "low": 109.2,
        "close": 109.5, "volume": 2000,
    })
    result = analyze_liquidity_sweep(
        rows, left=1, right=1, volume_period=3,
        cluster_tolerance_ratio=0.001, min_cluster_points=2,
    )
    assert result["signal"] == "bearish_sweep"
    assert result["swept_cluster"]["side"] == "high"
    assert result["swept_cluster"]["points_count"] == 2
    assert result["lookahead_safe"] is True


def test_liquidity_cluster_parameters_are_validated():
    rows = history_with_sweep("bearish")
    with pytest.raises(ValueError, match="cluster_tolerance_ratio"):
        analyze_liquidity_sweep(rows, cluster_tolerance_ratio=0)
    with pytest.raises(ValueError, match="min_cluster_points"):
        analyze_liquidity_sweep(rows, min_cluster_points=1)
