import pytest

from backend.backtest.market_regime import (
    classify_market_regimes,
    summarize_trades_by_regime,
)


def make_candles(closes, spread=1):
    return [
        {
            "open": close,
            "high": close + spread,
            "low": close - spread,
            "close": close,
        }
        for close in closes
    ]


def classify(candles):
    return classify_market_regimes(
        candles,
        fast_period=3,
        slow_period=5,
        atr_period=2,
        volatility_lookback=3,
        trend_threshold=0.001,
        volatility_multiplier=1.5,
    )


def test_classifies_bullish_and_bearish_trends():
    bullish = classify(make_candles([100 + i for i in range(20)]))
    bearish = classify(make_candles([120 - i for i in range(20)]))

    assert bullish["regimes"][-1]["trend"] == "bullish"
    assert bearish["regimes"][-1]["trend"] == "bearish"
    assert bullish["lookahead_safe"] is True
    assert bullish["classifier_version"] == "market_regime_v1"


def test_classifies_sideways_market():
    result = classify(make_candles([100] * 20))
    assert result["regimes"][-1]["trend"] == "sideways"


def test_detects_high_volatility_spike():
    candles = make_candles([100] * 20)
    candles[-1]["high"] = 115
    candles[-1]["low"] = 85
    result = classify(candles)
    assert result["regimes"][-1]["volatility"] == "high"


def test_regime_labels_are_not_changed_by_future_candles():
    candles = make_candles([100 + i for i in range(25)])
    prefix_result = classify(candles[:20])
    full_result = classify(candles + make_candles([500, 600, 700]))
    assert prefix_result["regimes"] == full_result["regimes"][:20]


def test_marks_insufficient_history_as_warmup():
    result = classify(make_candles([100] * 6))
    assert result["regimes"][0]["regime"] == "warmup"
    assert result["classified_candles"] == 2


def test_summarizes_trades_by_entry_regime():
    regimes = [
        {"index": 0, "regime": "warmup"},
        {"index": 1, "regime": "bullish_normal"},
        {"index": 2, "regime": "bearish_high"},
    ]
    result = summarize_trades_by_regime(
        {
            "trades": [
                {"entry_index": 1, "net_pnl": 12, "fees": 1},
                {"entry_index": 1, "net_pnl": -4, "fees": 0.5},
                {"entry_index": 2, "net_pnl": 3, "fees": 0.2},
            ]
        },
        {"regimes": regimes},
    )

    assert result["trade_count"] == 3
    assert result["attribution"] == "entry_candle_regime"
    assert result["groups"][0]["regime"] == "bullish_normal"
    assert result["groups"][0]["net_profit"] == 8
    assert result["groups"][0]["trades"] == 2
    assert result["groups"][1]["profit_factor"] == "infinity"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"fast_period": 0},
        {"fast_period": 5, "slow_period": 5},
        {"atr_period": True},
        {"volatility_lookback": 1},
        {"trend_threshold": -0.1},
        {"volatility_multiplier": 1},
    ],
)
def test_rejects_invalid_classifier_configuration(kwargs):
    config = {
        "fast_period": 3,
        "slow_period": 5,
        "atr_period": 2,
        "volatility_lookback": 3,
    }
    config.update(kwargs)
    with pytest.raises(ValueError):
        classify_market_regimes(make_candles([100] * 20), **config)


def test_rejects_invalid_candle_prices():
    candles = make_candles([100] * 20)
    candles[4]["high"] = 1
    with pytest.raises(ValueError):
        classify(candles)


@pytest.mark.parametrize(
    "trade",
    [
        {"entry_index": True, "net_pnl": 1, "fees": 0},
        {"entry_index": 99, "net_pnl": 1, "fees": 0},
        {"entry_index": 1, "net_pnl": float("nan"), "fees": 0},
        {"entry_index": 1, "net_pnl": 1, "fees": -1},
    ],
)
def test_trade_attribution_rejects_invalid_records(trade):
    with pytest.raises(ValueError):
        summarize_trades_by_regime(
            {"trades": [trade]},
            {"regimes": [{"regime": "warmup"}, {"regime": "bullish_normal"}]},
        )


def test_summarizes_trades_by_prior_closed_signal_candle():
    result = summarize_trades_by_regime(
        {
            "trades": [{
                "entry_index": 5,
                "regime_index": 4,
                "net_pnl": 2.0,
                "fees": 0.1,
            }],
        },
        {
            "regimes": [
                {"index": 0, "regime": "warmup"},
                {"index": 1, "regime": "warmup"},
                {"index": 2, "regime": "warmup"},
                {"index": 3, "regime": "warmup"},
                {"index": 4, "regime": "bullish_normal"},
                {"index": 5, "regime": "bearish_high"},
            ],
        },
        index_field="regime_index",
    )

    assert result["attribution"] == "signal_candle_regime"
    assert result["groups"][0]["regime"] == "bullish_normal"
    assert result["groups"][0]["net_profit"] == 2.0
