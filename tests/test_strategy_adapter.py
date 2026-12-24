import math

import pytest

from backend.backtest.backtest_engine import (
    BacktestEngine,
    StrategyHistory,
)
from backend.backtest.strategy_adapter import RuleBasedBacktestStrategy


def make_klines(count=100, bearish=False):
    interval_ms = 300_000
    klines = []

    for index in range(count):
        base = (
            150 - index * 0.1
            if bearish
            else 100 + index * 0.1
        )
        close = base + 2 * math.sin(index * math.pi / 5)
        open_time = index * interval_ms

        klines.append({
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000,
            "open_time": open_time,
            "close_time": open_time + interval_ms - 1,
        })

    return klines


def make_history(klines):
    return StrategyHistory(
        [candle["close"] for candle in klines],
        klines,
    )


def test_rule_strategy_waits_for_sufficient_history():
    strategy = RuleBasedBacktestStrategy()

    assert strategy(make_history(make_klines(20))) == "hold"


def test_rule_strategy_generates_long_with_dynamic_stop_and_target():
    klines = make_klines(100)
    strategy = RuleBasedBacktestStrategy(
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )

    signal = strategy(make_history(klines))

    assert signal["signal"] == "long"
    assert signal["stop_loss"] < klines[-1]["close"]
    assert signal["take_profit"] > klines[-1]["close"]
    assert signal["is_altcoin"] is False
    assert signal["short_approved"] is False
    assert signal["risk_reward_ratio"] > 0


def test_rule_strategy_requires_short_guard_approval():
    klines = make_klines(93, bearish=True)
    strategy = RuleBasedBacktestStrategy(
        atr_multiplier=0.5,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )

    signal = strategy(make_history(klines))

    assert signal["signal"] == "short"
    assert signal["stop_loss"] > klines[-1]["close"]
    assert signal["take_profit"] < klines[-1]["close"]
    assert signal["short_approved"] is True


def test_backtest_engine_runs_shared_rule_strategy():
    klines = make_klines(100)
    last_close = klines[-1]["close"]
    next_open_time = klines[-1]["open_time"] + 300_000
    klines.append({
        "open": last_close,
        "high": last_close + 0.1,
        "low": last_close - 0.1,
        "close": last_close + 0.05,
        "volume": 1000,
        "open_time": next_open_time,
        "close_time": next_open_time + 299_999,
    })

    adapter = RuleBasedBacktestStrategy(
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )
    engine = BacktestEngine(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )

    def strategy(history):
        if len(history) == 100:
            return adapter(history)
        return "hold"

    result = engine.run(klines, strategy)

    assert result["total_trades"] == 1
    trade = result["trades"][0]
    assert trade["side"] == "long"
    assert trade["take_profit"] is not None
    assert trade["stop_loss"] is not None
    assert trade["risk_reward_ratio"] > 0
    assert trade["reason"] == "end_of_data"


def test_rule_strategy_altcoin_flag_flows_into_backtest_signal():
    strategy = RuleBasedBacktestStrategy(
        is_altcoin=True,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )

    signal = strategy(make_history(make_klines(100)))

    assert signal["signal"] == "long"
    assert signal["is_altcoin"] is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"is_altcoin": 1},
        {"trend_short_period": True},
        {"trend_short_period": 50, "trend_long_period": 20},
        {"atr_multiplier": 0},
        {"atr_multiplier": 6},
        {"min_risk_reward_ratio": 0},
        {"min_risk_reward_ratio": float("nan")},
        {"min_risk_reward_ratio": float("inf")},
        {"min_altcoin_risk_reward_ratio": float("nan")},
        {"min_altcoin_risk_reward_ratio": float("inf")},
        {"min_altcoin_risk_reward_ratio": True},
        {"min_altcoin_risk_reward_ratio": 0.5, "min_risk_reward_ratio": 1},
    ],
)
def test_rule_strategy_rejects_invalid_configuration(kwargs):
    with pytest.raises(ValueError):
        RuleBasedBacktestStrategy(**kwargs)
