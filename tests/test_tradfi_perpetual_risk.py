import pytest

from backend.risk.tradfi_perpetual_risk import evaluate_tradfi_position_risk


def _risk(**overrides):
    values = {
        "symbol": "NVDAUSDT",
        "side": "long",
        "quantity": 1,
        "entry_price": 100,
        "mark_price": 100,
        "isolated_margin": 40,
        "margin_tiers": [{
            "max_notional": None,
            "initial_margin_rate": 0.1,
            "maintenance_margin_rate": 0.05,
            "maintenance_amount": 0,
        }],
        "taker_fee_rate": 0.0005,
        "funding_rate": 0.0001,
        "funding_periods": 3,
        "adverse_gap_fraction": 0.1,
        "exit_slippage_fraction": 0.002,
        "liquidation_fee_rate": 0.01,
        "settlement_currency": "USDT",
        "margin_tier_source": "sanitized_exchange_account_bracket_fixture",
        "fee_source": "explicit_paper_assumption",
        "funding_source": "official_funding_rate_snapshot",
        "inputs_as_of_ms": 1800000000000,
    }
    values.update(overrides)
    return evaluate_tradfi_position_risk(**values)


def test_tradfi_risk_model_includes_fees_funding_margin_and_gap_costs():
    result = _risk()
    assert result["status"] == "success"
    assert result["allowed"] is False
    assert result["settlement_currency"] == "USDT"
    assert result["entry_taker_fee_reserve"] > 0
    assert result["exit_taker_fee_reserve"] > 0
    assert result["funding_cash_flow_estimate"] < 0
    assert result["funding_debit_reserve"] > 0
    assert result["adverse_gap_loss"] == 10
    assert result["maintenance_margin_estimate"] == 5
    assert result["liquidation_estimate"]["status"] == "success"
    assert result["automatic_trading_allowed"] is False


def test_positive_funding_is_cost_for_longs_and_income_for_shorts():
    long = _risk(side="long")
    short = _risk(side="short")
    assert long["funding_cash_flow_estimate"] < 0
    assert short["funding_cash_flow_estimate"] > 0
    assert short["funding_debit_reserve"] == 0


def test_negative_funding_reverses_cash_flow_direction():
    long = _risk(side="long", funding_rate=-0.001)
    short = _risk(side="short", funding_rate=-0.001)
    assert long["funding_cash_flow_estimate"] > 0
    assert short["funding_cash_flow_estimate"] < 0


def test_fee_and_funding_reserves_can_exhaust_margin_and_block():
    result = _risk(
        isolated_margin=0.1,
        taker_fee_rate=0.01,
        funding_rate=0.1,
        funding_periods=10,
    )
    assert result["status"] == "success"
    assert result["allowed"] is False
    assert "fees_and_funding_consume_margin" in result["breaches"]


@pytest.mark.parametrize("overrides", [
    {"margin_tier_source": ""},
    {"fee_source": ""},
    {"funding_source": ""},
    {"inputs_as_of_ms": 0},
    {"settlement_currency": "usdt"},
    {"funding_periods": -1},
    {"adverse_gap_fraction": 1.1},
])
def test_missing_or_invalid_source_and_risk_inputs_fail_closed(overrides):
    result = _risk(**overrides)
    assert result["status"] == "rejected"
    assert result["allowed"] is False
    assert result["automatic_trading_allowed"] is False


def test_official_funding_history_regular_and_special_events_are_accounted_separately():
    events = [
        {
            "symbol": "NVDAUSDT", "fundingRate": "0.001",
            "fundingTime": 1800000000000, "markPrice": "100",
            "rateType": "Regular",
        },
        {
            "symbol": "NVDAUSDT", "fundingRate": "-0.002",
            "fundingTime": 1800000288000, "markPrice": "110",
            "rateType": "Special",
        },
    ]
    long = _risk(funding_events=events)
    short = _risk(side="short", funding_events=events)
    assert long["funding_method"] == "official_funding_rate_history_events"
    assert long["funding_event_count"] == 2
    assert long["funding_rate_type_counts"] == {"Regular": 1, "Special": 1}
    assert long["funding_cash_flow_estimate"] > 0
    assert short["funding_cash_flow_estimate"] < 0


def test_official_funding_events_reject_wrong_symbol_order_and_unknown_rate_type():
    wrong_symbol = [{
        "symbol": "OTHERUSDT", "fundingRate": "0.001",
        "fundingTime": 1800000000000, "markPrice": "100",
        "rateType": "Regular",
    }]
    result = _risk(funding_events=wrong_symbol)
    assert result["status"] == "rejected"
    assert result["allowed"] is False
    duplicate_time = [
        {"symbol": "NVDAUSDT", "fundingRate": "0.001", "fundingTime": 1800000000000, "markPrice": "100", "rateType": "Regular"},
        {"symbol": "NVDAUSDT", "fundingRate": "0.001", "fundingTime": 1800000000000, "markPrice": "100", "rateType": "Special"},
    ]
    assert _risk(funding_events=duplicate_time)["status"] == "rejected"
    unknown_type = [{
        "symbol": "NVDAUSDT", "fundingRate": "0.001",
        "fundingTime": 1800000000000, "markPrice": "100",
        "rateType": "Unexpected",
    }]
    assert _risk(funding_events=unknown_type)["status"] == "rejected"
