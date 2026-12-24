import pytest

from backend.backtest.monte_carlo import extract_trade_returns, run_monte_carlo


def test_bootstrap_is_reproducible_and_returns_risk_distribution():
    returns = [0.02, -0.01, 0.015, -0.03, 0.01]
    first = run_monte_carlo(returns, simulations=500, seed=7)
    second = run_monte_carlo(returns, simulations=500, seed=7)

    assert first == second
    assert first["method"] == "bootstrap"
    assert first["sample_trades"] == 5
    assert 0 <= first["bankruptcy_probability"] <= 100
    assert first["p05_final_balance"] <= first["median_final_balance"]
    assert first["median_final_balance"] <= first["p95_final_balance"]
    assert 0 <= first["median_max_drawdown"] <= first["p95_max_drawdown"] <= 100


def test_shuffle_preserves_trade_sample_and_is_order_invariant_for_final_equity():
    returns = [0.1, -0.05, 0.02, -0.01]
    result = run_monte_carlo(
        returns, simulations=300, method="shuffle", seed=11
    )
    product = 200 * (1 + 0.1) * (1 - 0.05) * (1 + 0.02) * (1 - 0.01)

    assert result["sample_trades"] == len(returns)
    assert result["p05_final_balance"] == pytest.approx(product)
    assert result["p95_final_balance"] == pytest.approx(product)


def test_bootstrap_reports_bankruptcy_when_sample_contains_loss_over_100_percent():
    result = run_monte_carlo(
        [0.01, -1.2], simulations=100, seed=3
    )

    assert result["bankruptcy_probability"] > 0
    assert result["p95_max_drawdown"] == 100


@pytest.mark.parametrize(
    "kwargs",
    [
        {"trade_returns": []},
        {"trade_returns": [0.1, float("nan")]},
        {"trade_returns": [True]},
        {"trade_returns": [0.1], "initial_balance": 0},
        {"trade_returns": [0.1], "simulations": 99},
        {"trade_returns": [0.1], "simulations": True},
        {"trade_returns": [0.1], "method": "unknown"},
        {"trade_returns": [0.1], "method": "block_bootstrap", "block_size": 0},
        {"trade_returns": [0.1], "method": "block_bootstrap", "block_size": 2},
        {"trade_returns": [0.1], "seed": True},
    ],
)
def test_monte_carlo_rejects_invalid_inputs(kwargs):
    with pytest.raises(ValueError):
        run_monte_carlo(**kwargs)


def test_bootstrap_rejects_extreme_return_that_overflows_equity():
    with pytest.raises(ValueError, match="溢出"):
        run_monte_carlo([1e308], initial_balance=200, simulations=100)


def test_extract_trade_returns_uses_net_pnl_and_previous_equity():
    result = {
        "initial_balance": 200,
        "final_balance": 198,
        "trades": [
            {
                "gross_pnl": 5,
                "fees": 1,
                "net_pnl": 4,
                "balance": 204,
                "bankrupt": False,
            },
            {
                "gross_pnl": -5,
                "fees": 1,
                "net_pnl": -6,
                "balance": 198,
                "bankrupt": False,
            },
        ],
    }

    returns = extract_trade_returns(result)

    assert returns == pytest.approx([0.02, -6 / 204])
    report = run_monte_carlo(
        returns, initial_balance=200, simulations=100, method="shuffle"
    )
    assert report["sample_trades"] == 2


def test_extract_trade_returns_rejects_inconsistent_balance_chain():
    result = {
        "initial_balance": 200,
        "final_balance": 205,
        "trades": [{
            "gross_pnl": 5,
            "fees": 0,
            "net_pnl": 5,
            "balance": 206,
            "bankrupt": False,
        }],
    }

    with pytest.raises(ValueError, match="余额链"):
        extract_trade_returns(result)


def test_extract_trade_returns_rejects_trades_after_bankruptcy():
    result = {
        "initial_balance": 200,
        "final_balance": 10,
        "trades": [
            {
                "gross_pnl": -210,
                "fees": 0,
                "net_pnl": -210,
                "balance": -10,
                "bankrupt": True,
            },
            {
                "gross_pnl": 20,
                "fees": 0,
                "net_pnl": 20,
                "balance": 10,
                "bankrupt": False,
            },
        ],
    }

    with pytest.raises(ValueError, match="破产后"):
        extract_trade_returns(result)


def test_block_bootstrap_is_reproducible_and_reports_method():
    returns = [0.02, 0.01, -0.03, -0.02, 0.015, -0.01]
    first = run_monte_carlo(
        returns,
        simulations=300,
        method="block_bootstrap",
        block_size=2,
        seed=19,
    )
    second = run_monte_carlo(
        returns,
        simulations=300,
        method="block_bootstrap",
        block_size=2,
        seed=19,
    )

    assert first == second
    assert first["method"] == "block_bootstrap"
    assert first["sample_trades"] == len(returns)
