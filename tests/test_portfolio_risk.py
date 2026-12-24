"""账户组合敞口、相关性和止损风险预算测试。"""

import pytest

from backend.risk.portfolio_risk import (
    PortfolioRiskLimits,
    PortfolioRiskManager,
)


def position(symbol, *, is_altcoin=False, side="long", entry=100, stop=99, qty=0.1, approved=False):
    return {
        "symbol": symbol,
        "side": side,
        "quantity": qty,
        "entry_price": entry,
        "stop_loss": stop,
        "is_altcoin": is_altcoin,
        "short_approved": approved,
    }


def test_portfolio_risk_enforces_single_position_and_stop_budget():
    manager = PortfolioRiskManager()
    result = manager.evaluate(
        [position("BTCUSDT", qty=0.5), position("ETHUSDT", qty=0.5)],
        account_equity=200,
        correlations={"BTCUSDT": {"ETHUSDT": 0.9}},
    )
    assert result["allowed"] is False
    assert "position_count_limit" in result["breaches"]
    assert "gross_exposure_limit" in result["breaches"]
    assert result["order_submitted"] is False


def test_portfolio_risk_limits_altcoin_and_unapproved_shorts():
    manager = PortfolioRiskManager()
    altcoin = manager.evaluate(
        [position("DOGEUSDT", is_altcoin=True, qty=0.6)],
        account_equity=200,
    )
    assert "altcoin_exposure_limit" in altcoin["breaches"]
    assert "altcoin_stop_risk_limit:DOGEUSDT" in altcoin["breaches"]

    short = manager.evaluate(
        [position("BTCUSDT", side="short", entry=100, stop=101)],
        account_equity=200,
    )
    assert "short_not_approved:BTCUSDT" in short["breaches"]


def test_portfolio_risk_aggregates_highly_correlated_exposure():
    limits = PortfolioRiskLimits(
        max_positions=3,
        max_gross_exposure_fraction=0.5,
        max_single_symbol_exposure_fraction=0.3,
        max_altcoin_exposure_fraction=0.2,
        max_portfolio_risk_fraction=0.02,
        max_correlated_exposure_fraction=0.2,
    )
    manager = PortfolioRiskManager(limits)
    positions = [
        position("BTCUSDT", qty=0.3),
        position("ETHUSDT", qty=0.3),
    ]
    result = manager.evaluate(
        positions, account_equity=200,
        correlations={"BTCUSDT": {"ETHUSDT": 0.95}},
    )
    assert "correlated_exposure_limit:BTCUSDT,ETHUSDT" in result["breaches"]
    assert result["correlation_clusters"][0]["symbols"] == ["BTCUSDT", "ETHUSDT"]


def test_portfolio_risk_does_not_assume_unknown_correlation():
    limits = PortfolioRiskLimits(
        max_positions=3,
        max_gross_exposure_fraction=0.5,
        max_single_symbol_exposure_fraction=0.3,
        max_altcoin_exposure_fraction=0.2,
        max_portfolio_risk_fraction=0.02,
        max_correlated_exposure_fraction=0.2,
    )
    result = PortfolioRiskManager(limits).evaluate(
        [position("BTCUSDT", qty=0.1), position("ETHUSDT", qty=0.1)],
        account_equity=200,
    )
    assert result["unknown_correlation_pairs"] == [["BTCUSDT", "ETHUSDT"]]
    assert all(len(item["symbols"]) == 1 for item in result["correlation_clusters"])


def test_portfolio_risk_rejects_invalid_stops_and_correlations():
    manager = PortfolioRiskManager()
    with pytest.raises(ValueError, match="止损必须低于"):
        manager.evaluate(
            [position("BTCUSDT", entry=100, stop=100)],
            account_equity=200,
        )
    with pytest.raises(ValueError, match="相关系数必须"):
        manager.evaluate(
            [position("BTCUSDT"), position("ETHUSDT")],
            account_equity=200,
            correlations={"BTCUSDT": {"ETHUSDT": 2}},
        )
