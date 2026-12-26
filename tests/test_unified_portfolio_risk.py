"""Cross-asset portfolio risk gate tests."""
import pytest

from backend.risk.unified_portfolio_risk import (
    UnifiedPortfolioRiskLimits,
    UnifiedPortfolioRiskManager,
)


def position(asset_class, symbol, **overrides):
    value = {
        "asset_class": asset_class,
        "symbol": symbol,
        "side": "long",
        "quote_currency": "USD" if asset_class == "us_equity" else "USDT",
        "notional_base": 20,
        "margin_required_base": 20,
        "stop_risk_base": 1,
        "gap_stress_loss_base": 0,
        "fx_rate_fresh": True,
        "is_altcoin": False,
        "short_approved": False,
    }
    value.update(overrides)
    return value


def test_shared_portfolio_risk_aggregates_both_asset_classes():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_positions=2,
            max_total_gross_exposure_fraction=0.3,
            max_crypto_gross_exposure_fraction=0.2,
            max_equity_gross_exposure_fraction=0.2,
            max_total_stop_risk_fraction=0.02,
            max_crypto_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
        )
    )
    result = manager.evaluate(
        [position("crypto", "BTCUSDT"), position("us_equity", "SPY")],
        account_equity=100, available_buying_power_base=100,
    )
    assert result["allowed"] is False
    assert "total_gross_exposure_limit" in result["breaches"]
    assert result["metrics"]["crypto_gross_exposure_base"] == 20
    assert result["metrics"]["equity_gross_exposure_base"] == 20
    assert result["order_submitted"] is False


def test_equity_leverage_requires_all_margin_gap_and_liquidity_gates():
    manager = UnifiedPortfolioRiskManager()
    leveraged = position(
        "us_equity", "SPY", notional_base=40, margin_required_base=20,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=False,
    )
    result = manager.evaluate([leveraged], account_equity=100, available_buying_power_base=100)
    assert "equity_leverage_gates_incomplete:us_equity:SPY" in result["breaches"]


def test_equity_leverage_is_permitted_only_after_all_gates_and_within_risk_budget():
    limits = UnifiedPortfolioRiskLimits(
        max_total_gross_exposure_fraction=0.6,
        max_equity_gross_exposure_fraction=0.6,
        max_total_stop_risk_fraction=0.02,
        max_equity_stop_risk_fraction=0.02,
    )
    manager = UnifiedPortfolioRiskManager(limits)
    leveraged = position(
        "us_equity", "SPY", notional_base=40, margin_required_base=20,
        stop_risk_base=1, gap_stress_loss_base=0.5,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=True,
    )
    result = manager.evaluate([leveraged], account_equity=100, available_buying_power_base=100)
    assert result["allowed"] is True
    assert result["positions"][0]["leverage"] == 2
    assert result["metrics"]["total_stressed_stop_risk_fraction"] == 0.015


@pytest.mark.parametrize("leverage", [2.0, 3.0])
def test_mainstream_crypto_2x_and_3x_are_allowed_only_when_all_gates_pass(leverage):
    manager = UnifiedPortfolioRiskManager()
    leveraged = position(
        "crypto", "BTCUSDT", notional_base=100 * leverage,
        margin_required_base=100, stop_risk_base=0.2, gap_stress_loss_base=0.1,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=True,
    )
    result = manager.evaluate([leveraged], account_equity=100, available_buying_power_base=100)
    assert result["allowed"] is True
    assert result["positions"][0]["leverage"] == leverage

def test_mainstream_crypto_1x_does_not_require_leverage_gates():
    result = UnifiedPortfolioRiskManager().evaluate(
        [position("crypto", "BTCUSDT", stop_risk_base=0.2)],
        account_equity=100, available_buying_power_base=100,
    )
    assert result["allowed"] is True

def test_altcoin_leverage_remains_disabled():
    leveraged = position(
        "crypto", "DOGEUSDT", is_altcoin=True, notional_base=40, margin_required_base=20,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=True,
    )
    result = UnifiedPortfolioRiskManager().evaluate([leveraged], account_equity=100, available_buying_power_base=100)
    assert "altcoin_leverage_disabled:crypto:DOGEUSDT" in result["breaches"]
    assert result["allowed"] is False

def test_mainstream_crypto_above_3x_is_blocked_and_requires_human_notification():
    leveraged = position(
        "crypto", "BTCUSDT", notional_base=120, margin_required_base=30,
        stop_risk_base=0.2, gap_stress_loss_base=0.1,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=True,
    )
    result = UnifiedPortfolioRiskManager().evaluate([leveraged], account_equity=100, available_buying_power_base=100)
    assert "crypto_leverage_limit:crypto:BTCUSDT" in result["breaches"]
    assert "human_approval_required:crypto_leverage_exceeds_configured_cap:crypto:BTCUSDT" in result["breaches"]
    assert result["human_notification_required"] is True
    assert result["human_approval_required"] is True
    assert result["allowed"] is False


def test_stale_fx_and_unapproved_short_are_blocked():
    manager = UnifiedPortfolioRiskManager()
    result = manager.evaluate(
        [position("us_equity", "SPY", side="short", fx_rate_fresh=False)],
        account_equity=100, available_buying_power_base=100,
    )
    assert "stale_or_missing_fx:us_equity:SPY" in result["breaches"]
    assert "short_not_approved:us_equity:SPY" in result["breaches"]


def test_crypto_directional_short_is_blocked_even_with_approval_flag():
    result = UnifiedPortfolioRiskManager().evaluate(
        [position("crypto", "BTCUSDT", side="short", short_approved=True)],
        account_equity=100, available_buying_power_base=100,
    )
    assert "crypto_directional_short_disabled:crypto:BTCUSDT" in result["breaches"]
    assert result["allowed"] is False
def test_altcoin_gets_stricter_exposure_and_stop_risk_limits():
    manager = UnifiedPortfolioRiskManager()
    result = manager.evaluate(
        [position(
            "crypto", "DOGEUSDT", is_altcoin=True,
            notional_base=70, stop_risk_base=0.6,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert "altcoin_exposure_limit" in result["breaches"]
    assert "altcoin_stop_risk_limit" in result["breaches"]


def test_position_count_and_invalid_asset_class_are_rejected():
    manager = UnifiedPortfolioRiskManager()
    with pytest.raises(ValueError, match="asset_class"):
        manager.evaluate([position("stock", "SPY")], account_equity=100, available_buying_power_base=100)
    result = manager.evaluate(
        [position("crypto", "BTCUSDT"), position("us_equity", "SPY")],
        account_equity=100, available_buying_power_base=100,
    )
    assert "position_count_limit" in result["breaches"]


def test_missing_required_boolean_is_rejected():
    manager = UnifiedPortfolioRiskManager()
    item = position("crypto", "BTCUSDT")
    item["fx_rate_fresh"] = "yes"
    with pytest.raises(ValueError, match="fx_rate_fresh"):
        manager.evaluate([item], account_equity=100, available_buying_power_base=100)


def test_shared_buying_power_blocks_overcommitted_margin():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_total_gross_exposure_fraction=0.6,
            max_equity_gross_exposure_fraction=0.6,
            max_total_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
        )
    )
    leveraged = position(
        "us_equity", "SPY", notional_base=40, margin_required_base=40,
    )
    result = manager.evaluate(
        [leveraged], account_equity=100, available_buying_power_base=20,
    )
    assert "insufficient_buying_power" in result["breaches"]

def test_equity_leverage_above_conservative_cap_is_blocked():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_total_gross_exposure_fraction=1.0,
            max_equity_gross_exposure_fraction=1.0,
            max_total_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
            max_equity_leverage=2.0,
        )
    )
    leveraged = position(
        "us_equity", "SPY", notional_base=60, margin_required_base=20,
        stop_risk_base=1, gap_stress_loss_base=0.5,
        margin_model_ready=True, gap_stress_tested=True,
        liquidity_ok=True, margin_coverage_ok=True,
    )
    result = manager.evaluate(
        [leveraged], account_equity=100, available_buying_power_base=100
    )
    assert "equity_leverage_limit:us_equity:SPY" in result["breaches"]
    assert result["allowed"] is False

def test_equity_and_altcoin_positions_are_mutually_exclusive():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_positions=2,
            max_total_gross_exposure_fraction=3.0,
            max_crypto_gross_exposure_fraction=0.70,
            max_equity_gross_exposure_fraction=3.0,
            max_total_stop_risk_fraction=0.02,
            max_crypto_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
            max_altcoin_exposure_fraction=0.65,
        )
    )
    result = manager.evaluate(
        [
            position("crypto", "DOGEUSDT", is_altcoin=True),
            position("us_equity", "SPY"),
        ],
        account_equity=100, available_buying_power_base=100,
    )
    assert "equity_altcoin_mutual_exclusion" in result["breaches"]
    assert result["allowed"] is False


def test_altcoin_exposure_cap_is_65_percent_of_unified_equity():
    limits = UnifiedPortfolioRiskLimits(
        max_total_gross_exposure_fraction=3.0,
        max_crypto_gross_exposure_fraction=0.70,
        max_altcoin_exposure_fraction=0.65,
        max_total_stop_risk_fraction=0.02,
        max_crypto_stop_risk_fraction=0.02,
        max_altcoin_stop_risk_fraction=0.02,
    )
    manager = UnifiedPortfolioRiskManager(limits)
    result = manager.evaluate(
        [position("crypto", "DOGEUSDT", is_altcoin=True, notional_base=66)],
        account_equity=100, available_buying_power_base=100,
    )
    assert "altcoin_exposure_limit" in result["breaches"]


def test_equity_leverage_over_3x_is_blocked_and_requires_human_notification():
    limits = UnifiedPortfolioRiskLimits(
        max_total_gross_exposure_fraction=3.0,
        max_equity_gross_exposure_fraction=3.0,
        max_total_stop_risk_fraction=0.02,
        max_equity_stop_risk_fraction=0.02,
        max_equity_leverage=3.0,
    )
    result = UnifiedPortfolioRiskManager(limits).evaluate(
        [position(
            "us_equity", "SPY", notional_base=70, margin_required_base=20,
            stop_risk_base=0.5, margin_model_ready=True,
            gap_stress_tested=True, liquidity_ok=True, margin_coverage_ok=True,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert "equity_leverage_limit:us_equity:SPY" in result["breaches"]
    assert result["human_notification_required"] is True
    assert result["human_approval_required"] is True
    assert result["allowed"] is False


def test_equity_3x_is_only_allowed_when_all_risk_gates_pass():
    limits = UnifiedPortfolioRiskLimits(
        max_total_gross_exposure_fraction=3.0,
        max_equity_gross_exposure_fraction=3.0,
        max_total_stop_risk_fraction=0.02,
        max_equity_stop_risk_fraction=0.02,
        max_equity_leverage=3.0,
    )
    result = UnifiedPortfolioRiskManager(limits).evaluate(
        [position(
            "us_equity", "SPY", notional_base=60, margin_required_base=20,
            stop_risk_base=0.5, margin_model_ready=True,
            gap_stress_tested=True, liquidity_ok=True, margin_coverage_ok=True,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert result["allowed"] is True



def test_canonical_us_equity_perpetual_asset_class_is_supported():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_total_gross_exposure_fraction=0.6,
            max_equity_gross_exposure_fraction=0.6,
            max_total_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
        )
    )
    equity_perp = position(
        "us_equity_perp", "NVDAUSDT", quote_currency="USDT",
        notional_base=40, margin_required_base=40, stop_risk_base=1,
    )
    result = manager.evaluate(
        [equity_perp], account_equity=100, available_buying_power_base=100,
    )
    assert result["allowed"] is True
    assert result["positions"][0]["asset_class"] == "us_equity_perp"
    assert result["metrics"]["equity_gross_exposure_base"] == 40


def test_canonical_equity_perp_remains_mutually_exclusive_with_altcoins():
    manager = UnifiedPortfolioRiskManager(
        UnifiedPortfolioRiskLimits(
            max_positions=2,
            max_total_gross_exposure_fraction=0.6,
            max_crypto_gross_exposure_fraction=0.3,
            max_equity_gross_exposure_fraction=0.3,
            max_total_stop_risk_fraction=0.02,
            max_crypto_stop_risk_fraction=0.02,
            max_equity_stop_risk_fraction=0.02,
        )
    )
    result = manager.evaluate(
        [
            position("crypto", "DOGEUSDT", is_altcoin=True, notional_base=10, stop_risk_base=0.1),
            position("us_equity_perp", "NVDAUSDT", quote_currency="USDT", notional_base=10, stop_risk_base=0.1),
        ],
        account_equity=100, available_buying_power_base=100,
    )
    assert "equity_altcoin_mutual_exclusion" in result["breaches"]
    assert result["allowed"] is False



def test_equity_perpetuals_can_use_up_to_5x_only_with_all_gates_and_shared_limits():
    limits = UnifiedPortfolioRiskLimits(
        max_total_gross_exposure_fraction=3.0,
        max_equity_gross_exposure_fraction=3.0,
        max_total_stop_risk_fraction=0.02,
        max_equity_stop_risk_fraction=0.02,
    )
    assert limits.max_crypto_leverage == 3.0
    assert limits.max_equity_leverage == 3.0
    assert limits.max_equity_perp_leverage == 5.0
    result = UnifiedPortfolioRiskManager(limits).evaluate(
        [position(
            "us_equity_perp", "NVDAUSDT", quote_currency="USDT",
            notional_base=100, margin_required_base=20,
            stop_risk_base=0.5, gap_stress_loss_base=0.5,
            margin_model_ready=True, gap_stress_tested=True,
            liquidity_ok=True, margin_coverage_ok=True,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert result["allowed"] is True
    assert result["positions"][0]["leverage"] == 5.0


def test_equity_perpetuals_above_5x_hard_cap_are_rejected():
    with pytest.raises(ValueError, match="max_equity_perp_leverage"):
        UnifiedPortfolioRiskLimits(max_equity_perp_leverage=5.01)


def test_equity_4x_is_blocked_when_any_required_market_risk_gate_is_missing():
    result = UnifiedPortfolioRiskManager().evaluate(
        [position(
            "us_equity_perp", "NVDAUSDT", quote_currency="USDT",
            notional_base=80, margin_required_base=20,
            margin_model_ready=True, gap_stress_tested=True,
            liquidity_ok=False, margin_coverage_ok=True,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert "equity_perp_leverage_gates_incomplete:us_equity_perp:NVDAUSDT" in result["breaches"]
    assert result["allowed"] is False



def test_non_perpetual_equity_leverage_remains_capped_at_3x():
    result = UnifiedPortfolioRiskManager().evaluate(
        [position(
            "us_equity", "SPY", notional_base=80, margin_required_base=20,
            stop_risk_base=0.5, gap_stress_loss_base=0.5,
            margin_model_ready=True, gap_stress_tested=True,
            liquidity_ok=True, margin_coverage_ok=True,
        )],
        account_equity=100, available_buying_power_base=100,
    )
    assert "equity_leverage_limit:us_equity:SPY" in result["breaches"]
    assert result["allowed"] is False
