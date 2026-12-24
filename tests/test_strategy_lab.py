import pytest

from backend.backtest.strategy_lab import run_strategy_experiments


def make_prices(count=20):
    prices = []
    close = 100
    for _ in range(count):
        prices.append({
            "open": close,
            "high": close + 1,
            "low": close - 1,
            "close": close,
        })
    return prices


def hold_strategy_factory():
    def strategy(history):
        return "hold"
    return strategy


def test_run_strategy_experiments_uses_shared_walk_forward_windows():
    result = run_strategy_experiments(
        prices=make_prices(),
        strategy_factories={
            "rule_v1": hold_strategy_factory,
            "rule_v2": hold_strategy_factory,
        },
        warmup_candles=5,
        test_candles=5,
        step_candles=5,
        engine_config={
            "initial_balance": 200,
            "fee_rate": 0,
            "slippage_rate": 0,
        },
    )

    assert result["status"] == "success"
    assert result["comparison"]["strategies_compared"] == 2
    assert result["comparison"]["shared_test_windows"] == 3
    assert result["selected_strategy"] is None
    assert result["deployment_authorized"] is False


def test_strategy_lab_rejects_fewer_than_two_strategies():
    with pytest.raises(ValueError, match="至少需要两套"):
        run_strategy_experiments(
            make_prices(),
            {"only_one": hold_strategy_factory},
            warmup_candles=5,
            test_candles=5,
        )


def test_strategy_lab_rejects_non_callable_factory():
    with pytest.raises(ValueError, match="必须可调用"):
        run_strategy_experiments(
            make_prices(),
            {
                "rule_v1": hold_strategy_factory,
                "rule_v2": None,
            },
            warmup_candles=5,
            test_candles=5,
        )


def test_strategy_lab_reports_failed_experiment():
    def broken_factory():
        raise RuntimeError("factory failed")

    with pytest.raises(ValueError, match="实验失败"):
        run_strategy_experiments(
            make_prices(),
            {
                "rule_v1": hold_strategy_factory,
                "broken": broken_factory,
            },
            warmup_candles=5,
            test_candles=5,
        )
