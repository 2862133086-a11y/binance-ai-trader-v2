import pytest

from backend.backtest.walk_forward import run_walk_forward
from backend.market_data.archive_activity_guard import retention_guard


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
            "min_risk_reward_ratio": 1.0,
            "min_altcoin_risk_reward_ratio": 1.0,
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
    observed_history_lengths = []

    def factory():
        def strategy(history):
            observed_history_lengths.append(len(history))
            return {
                "signal": "long",
                "stop_loss": 95,
                "take_profit": 105,
            }

        return strategy

    result = run_walk_forward(
        make_prices(12),
        factory,
        warmup_candles=5,
        test_candles=6,
        engine_config={
            "initial_balance": 200,
            "fee_rate": 0,
            "slippage_rate": 0,
            "min_risk_reward_ratio": 1.0,
            "min_altcoin_risk_reward_ratio": 1.0,
        },
    )

    assert result["total_folds"] == 1
    assert result["folds"][0]["result"]["total_trades"] == 1
    assert observed_history_lengths
    assert min(observed_history_lengths) > 5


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


def test_walk_forward_rejects_overlapping_out_of_sample_windows():
    with pytest.raises(ValueError, match="测试窗口重叠"):
        run_walk_forward(
            make_prices(40),
            lambda: lambda history: "hold",
            warmup_candles=5,
            test_candles=10,
            step_candles=5,
        )



def test_walk_forward_holds_activity_lease_against_retention(tmp_path):
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    blocked = []

    def factory():
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with retention_guard(coordination_db):
                pass
        blocked.append(True)
        return lambda history: "hold"

    result = run_walk_forward(
        make_prices(12),
        factory,
        warmup_candles=5,
        test_candles=6,
        activity_lock_database=coordination_db,
    )
    assert result["status"] == "success"
    assert blocked == [True]
