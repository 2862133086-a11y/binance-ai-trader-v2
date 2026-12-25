import pytest

from backend.risk.tradfi_settlement_currency import (
    authorize_contract_margin,
    available_margin_by_currency,
    settlement_currency,
)


def test_settlement_currency_comes_from_explicit_margin_asset_not_symbol_suffix():
    assert settlement_currency({
        "symbol": "XYZUSDT",
        "margin_asset": "USDC",
        "settlement_asset": "USDC",
    }) == "USDC"


def test_margin_balances_remain_segregated_by_currency():
    assert available_margin_by_currency(
        {"USDT": "100", "USDC": "40"},
        {"USDT": "25", "USDC": "10"},
    ) == {"USDC": "30", "USDT": "75"}


def test_usdt_balance_cannot_fund_usdc_settled_contract_without_usdc():
    result = authorize_contract_margin(
        {"symbol": "XYZUSDT", "margin_asset": "USDC"},
        balances={"USDT": "200"},
        reserved={"USDT": "0"},
        required_margin="20",
    )
    assert result["allowed"] is False
    assert result["currency"] == "USDC"
    assert result["available_margin"] == "0"
    assert result["fx_conversion_performed"] is False
    assert result["cross_currency_aggregation_performed"] is False


def test_usdc_contract_uses_only_usdc_balance():
    result = authorize_contract_margin(
        {"symbol": "XYZUSDT", "margin_asset": "USDC"},
        balances={"USDT": "200", "USDC": "35"},
        reserved={"USDT": "0", "USDC": "10"},
        required_margin="20",
    )
    assert result["allowed"] is True
    assert result["available_margin"] == "25"


def test_settlement_asset_conflict_is_rejected():
    with pytest.raises(ValueError, match="conflicts"):
        settlement_currency({
            "margin_asset": "USDT",
            "settlement_asset": "USDC",
        })


def test_reserved_margin_cannot_exceed_currency_balance():
    with pytest.raises(ValueError, match="exceeds"):
        available_margin_by_currency(
            {"USDT": "10", "USDC": "100"},
            {"USDT": "11"},
        )


def test_invalid_or_unknown_currency_fails_closed():
    with pytest.raises(ValueError, match="margin_asset"):
        settlement_currency({"symbol": "BTCUSDT"})
    with pytest.raises(ValueError, match="currency"):
        available_margin_by_currency({"USDT": "20", "usd": "30"}, {})
