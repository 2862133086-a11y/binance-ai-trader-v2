import pytest

from backend.backtest.walk_forward import run_walk_forward


def make_prices(count=25):
    interval_ms = 300_000
    prices = []

    for index in range(count):
        open_time = index * interval_ms
        prices.append({
            "open": 100,
            "high": 101,
            "low": 99,
            "close": 100,
            "volume": 1000,
            "open_time": open_time,
            "close_time": open_time + interval_ms - 1,
        })

    return prices


def strategy_factory_counter(counter):
    def factory():
        counter.append("created")

        def strategy(history):
            if len(history) == 6:
                return {
                    "signal": "long",
                    "stop_loss": 95,
                    "take_profit": 105,
                }
            return "hold"

        return strategy

    return factory


def test_walk_forward_uses_independent_chronological_test_windows():
    created = []

    result = run_walk_forward(
        make_prices(25),
        strategy_factory_counter(created),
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
    assert result["total_folds"] == 4
    assert len(created) == 4
    assert [
        (fold["test_start"], fold["test_end"])
        for fold in result["folds"]
    ] == [
        (5, 10),
        (10, 15),
        (15, 20),
        (20, 25),
    ]

    for fold in result["folds"]:
        assert fold["result"]["total_trades"] == 1
        assert fold["metrics"]["total_trades"] == 1
        assert fold["warmup_candles"] == 5


def test_walk_forward_does_not_trade_during_warmup():
    result = run_walk_forward(
        make_prices(12),
        lambda: (
            lambda history: {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 105,
            }
        ),
        warmup_candles=5,
        test_candles=6,
        engine_config={
            "initial_balance": 200,
            "fee_rate": 0,
            "slippage_rate": 0,
        },
    )

    assert result["total_folds"] == 1
    trade = result["folds"][0]["result"]["trades"][0]
    assert trade["entry_index"] == 6


@pytest.mark.parametrize(
    "kwargs",
    [
        {"warmup_candles": 0},
        {"test_candles": 0},
        {"step_candles": 0},
        {"warmup_candles": True},
        {"test_candles": 1.5},
        {"step_candles": False},
    ],
)
def test_walk_forward_rejects_invalid_window_configuration(kwargs):
    with pytest.raises(ValueError):
        run_walk_forward(
            make_prices(25),
            lambda: lambda history: "hold",
            **kwargs,
        )


def test_walk_forward_rejects_insufficient_data():
    with pytest.raises(ValueError, match="数据长度不足"):
        run_walk_forward(
            make_prices(5),
            lambda: lambda history: "hold",
            warmup_candles=5,
            test_candles=5,
        )


def test_walk_forward_rejects_invalid_strategy_factory():
    with pytest.raises(ValueError, match="strategy_factory"):
        run_walk_forward(
            make_prices(25),
            strategy_factory=None,
            warmup_candles=5,
            test_candles=5,
        )
