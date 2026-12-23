
import pytest

from backend.backtest.backtest_metrics import (
    calculate_max_drawdown,
    calculate_backtest_metrics,
)


def make_result(trades=None, initial_balance=200, final_balance=None):
    trades = trades or []

    if final_balance is None:
        final_balance = (
            trades[-1]["balance"]
            if trades
            else initial_balance
        )

    return {
        "initial_balance": initial_balance,
        "final_balance": final_balance,
        "trades": trades,
    }


def make_trade(pnl, balance):
    return {
        "net_pnl": pnl,
        "balance": balance,
    }


def test_empty_trades():
    result = calculate_backtest_metrics(
        make_result()
    )

    assert result["total_trades"] == 0
    assert result["net_profit"] == 0
    assert result["max_drawdown"] == 0


def test_profit_and_loss_statistics():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(-5, 205),
            make_trade(15, 220),
            make_trade(0, 220),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["total_trades"] == 4
    assert metrics["winning_trades"] == 2
    assert metrics["losing_trades"] == 1
    assert metrics["breakeven_trades"] == 1
    assert metrics["total_profit"] == 25
    assert metrics["total_loss"] == 5
    assert metrics["net_profit"] == 20
    assert metrics["profit_factor"] == 5


def test_max_drawdown():
    equity_curve = [200, 220, 180, 190, 160]

    result = calculate_max_drawdown(equity_curve)

    assert result == 27.27


def test_profit_factor_without_losses():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(20, 230),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["profit_factor"] == "infinity"


def test_invalid_equity_curve():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, float("nan")])


def test_negative_equity_is_rejected():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, -10])


def test_boolean_equity_is_rejected():
    with pytest.raises(ValueError):
        calculate_max_drawdown([200, True])


def test_invalid_trade_pnl_is_rejected():
    result = make_result(
        trades=[
            make_trade(float("inf"), 200),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_inconsistent_final_balance_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210),
        ],
        final_balance=250,
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_inconsistent_trade_balance_is_rejected():
    result = make_result(
        trades=[
            make_trade(10, 210),
            make_trade(10, 250),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)


def test_average_win_loss_ratio():
    result = make_result(
        trades=[
            make_trade(20, 220),
            make_trade(-10, 210),
            make_trade(30, 240),
        ]
    )

    metrics = calculate_backtest_metrics(result)

    assert metrics["average_profit"] == 25
    assert metrics["average_loss"] == 10
    assert metrics["average_win_loss_ratio"] == 2.5


def test_extremely_large_integer_is_rejected():
    result = make_result(
        trades=[
            make_trade(10**10000, 200),
        ]
    )

    with pytest.raises(ValueError):
        calculate_backtest_metrics(result)
