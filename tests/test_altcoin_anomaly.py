import math

import pytest

from backend.strategy.altcoin_anomaly import analyze_altcoin_anomaly


def make_klines(
    recent_closes=None,
    recent_volume=500,
    last_candle=None,
    baseline_volume=100,
):
    candles = []
    price = 100.0

    # 20根历史基准K线 + 1根泵升窗口参考K线
    for _ in range(21):
        candles.append({
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price,
            "volume": baseline_volume,
        })

    if recent_closes is None:
        recent_closes = [
            102 + index * 2
            for index in range(12)
        ]

    previous_close = 100.0
    for close in recent_closes[:-1]:
        candles.append({
            "open": previous_close,
            "high": max(previous_close, close) + 1,
            "low": min(previous_close, close) - 1,
            "close": close,
            "volume": recent_volume,
        })
        previous_close = close

    if last_candle is None:
        close = recent_closes[-1]
        last_candle = {
            "open": previous_close,
            "high": max(previous_close, close) + 1,
            "low": min(previous_close, close) - 1,
            "close": close,
            "volume": recent_volume,
        }

    candles.append(last_candle)
    return candles


def test_detects_pump_with_price_and_volume_surge():
    closes = [102 + index * 2 for index in range(12)]
    candles = make_klines(
        recent_closes=closes,
        last_candle={
            "open": 122,
            "high": 130,
            "low": 121,
            "close": 129,
            "volume": 500,
        },
    )

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "success"
    assert result["stage"] == "pump_detected"
    assert result["pump_detected"] is True
    assert result["volume_surge"] == 5
    assert result["short_executable"] is False


def test_detects_exhaustion_and_confirms_reversal_for_research_only():
    closes = [102 + index * 2 for index in range(12)]
    candles = make_klines(
        recent_closes=closes,
        last_candle={
            "open": 125,
            "high": 130,
            "low": 110,
            "close": 112,
            "volume": 500,
        },
    )

    result = analyze_altcoin_anomaly(
        candles, rolling_volume_change_ratio=3.0,
    )

    assert result["status"] == "success"
    assert result["stage"] == "reversal_confirmed"
    assert result["pump_detected"] is True
    assert result["exhaustion_signal"] is True
    assert result["reversal_confirmed"] is True
    assert result["anomaly_score"] == 100
    assert result["score_components"] == {
        "price": 20.0,
        "short_term_volume": 20.0,
        "rolling_24h_volume": 20.0,
        "early": 0.0,
        "exhaustion": 15.0,
        "reversal": 15.0,
        "moving_average_deviation": result["score_components"]["moving_average_deviation"],
    }
    assert result["short_executable"] is False
    assert "做空专项审核" in result["warning"]


def test_normal_market_does_not_trigger_pump_stage():
    closes = [100.2 + index * 0.1 for index in range(12)]
    candles = make_klines(
        recent_closes=closes,
        recent_volume=120,
    )

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "success"
    assert result["stage"] == "normal"
    assert result["pump_detected"] is False
    assert result["reversal_confirmed"] is False


def test_insufficient_data_is_reported():
    result = analyze_altcoin_anomaly(make_klines()[:20])

    assert result["status"] == "insufficient_data"
    assert result["short_executable"] is False


def test_invalid_kline_is_rejected():
    candles = make_klines()
    candles[-1]["close"] = float("nan")

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "error"
    assert result["stage"] == "invalid_data"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"lookback": True},
        {"lookback": 1},
        {"volume_period": 2},
        {"pump_return_threshold": float("nan")},
        {"early_move_threshold": float("nan")},
        {"early_volume_surge_threshold": float("nan")},
        {"volume_surge_threshold": 1},
        {"exhaustion_wick_ratio": 0},
        {"exhaustion_close_location": 1},
        {"rolling_volume_surge_threshold": 1},
    ],
)
def test_invalid_configuration_is_rejected(kwargs):
    with pytest.raises(ValueError):
        analyze_altcoin_anomaly(make_klines(), **kwargs)


def test_zero_volume_baseline_is_not_used():
    candles = make_klines(baseline_volume=0)

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "insufficient_data"
    assert "基准" in result["reason"]


def test_extreme_price_ratio_fails_closed_on_overflow():
    candles = make_klines()
    for candle in candles[:21]:
        candle.update({
            "open": 1e-308,
            "high": 1e-308,
            "low": 1e-308,
            "close": 1e-308,
            "volume": 1,
        })
    for candle in candles[21:]:
        candle.update({
            "open": 1e308,
            "high": 1e308,
            "low": 1e308,
            "close": 1e308,
            "volume": 1,
        })

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "error"
    assert result["short_executable"] is False


def test_recent_volume_overflow_fails_closed():
    candles = make_klines(recent_volume=1e308)

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "error"
    assert result["short_executable"] is False



def test_detects_early_move_before_full_pump_threshold():
    closes = [101 + index for index in range(12)]
    candles = make_klines(
        recent_closes=closes,
        recent_volume=250,
        last_candle={
            "open": 110,
            "high": 111,
            "low": 109,
            "close": 110,
            "volume": 250,
        },
    )

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "success"
    assert result["stage"] == "early_watch"
    assert result["early_move_detected"] is True
    assert result["pump_detected"] is False



def add_timestamps(candles):
    duration = 300_000
    for index, candle in enumerate(candles):
        candle["open_time"] = index * duration
        candle["close_time"] = (index + 1) * duration - 1
    return candles


@pytest.mark.parametrize(
    "mutation",
    ["duplicate", "out_of_order", "overlap", "boolean"],
)
def test_anomaly_analysis_rejects_invalid_kline_chronology(mutation):
    candles = add_timestamps(make_klines())
    if mutation == "duplicate":
        candles[-1]["open_time"] = candles[-2]["open_time"]
    elif mutation == "out_of_order":
        candles[-1]["open_time"] = candles[-2]["open_time"] - 300_000
    elif mutation == "overlap":
        candles[-1]["open_time"] = candles[-2]["close_time"]
    else:
        candles[-1]["open_time"] = True

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "error"
    assert result["stage"] == "invalid_data"


def test_anomaly_analysis_rejects_partial_timestamp_fields():
    candles = add_timestamps(make_klines())
    candles[-1].pop("close_time")

    result = analyze_altcoin_anomaly(candles)

    assert result["status"] == "error"
    assert "时间戳字段不完整" in result["reason"]


def test_rolling_volume_multiple_reaches_full_score_at_three_x():
    candles = make_klines()
    at_two = analyze_altcoin_anomaly(
        candles, rolling_volume_change_ratio=2.0,
    )
    at_three = analyze_altcoin_anomaly(
        candles, rolling_volume_change_ratio=3.0,
    )
    above_three = analyze_altcoin_anomaly(
        candles, rolling_volume_change_ratio=4.0,
    )
    assert at_two["score_components"]["rolling_24h_volume"] == 10.0
    assert at_three["score_components"]["rolling_24h_volume"] == 20.0
    assert above_three["score_components"]["rolling_24h_volume"] == 20.0
    assert at_three["rolling_volume_change_ratio"] == 3.0


def test_moving_average_deviation_score_increases_with_absolute_distance():
    near = make_klines(
        recent_closes=[100.2 + index * 0.05 for index in range(12)],
        recent_volume=100,
    )
    far = make_klines(
        recent_closes=[105 + index * 0.5 for index in range(12)],
        recent_volume=100,
    )

    near_result = analyze_altcoin_anomaly(near)
    far_result = analyze_altcoin_anomaly(far)

    near_factor = near_result["score_components"]["moving_average_deviation"]
    far_factor = far_result["score_components"]["moving_average_deviation"]
    assert 0 <= near_factor <= 15
    assert far_factor > near_factor
    assert far_result["moving_average_deviation"]["max_score"] == 15
    assert "MA20" in far_result["moving_average_deviation"]["averages"]
    assert far_result["short_executable"] is False


def test_missing_rolling_volume_data_adds_no_points():
    result = analyze_altcoin_anomaly(make_klines())
    assert result["rolling_volume_change_ratio"] is None
    assert result["score_components"]["rolling_24h_volume"] == 0.0
