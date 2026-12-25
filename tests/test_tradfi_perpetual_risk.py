import pytest

from backend.risk.tradfi_perpetual_risk import (
    build_conservative_tiers_from_contract_info,
    evaluate_tradfi_position_risk,
    normalize_funding_info,
)


def _risk(**overrides):
    values = {
        "symbol": "NVDAUSDT",
        "side": "long",
        "quantity": 1,
        "entry_price": 100,
        "mark_price": 100,
        "isolated_margin": 50,
        "leverage": 2,
        "project_max_leverage": 3,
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
        "market_take_bound": 0.3,
        "contract_rules_source": "binance_usdm_exchange_info",
        "contract_rules_as_of_ms": 1800000000000,
        "margin_currency": "USDT",
        "settlement_currency": "USDT",
        "margin_tier_source": "binance_public_contract_info_ws_conservative",
        "margin_tier_as_of_ms": 1800000000000,
        "fee_source": "explicit_conservative_paper_assumption",
        "fee_as_of_ms": 1800000000000,
        "funding_source": "binance_public_funding_rate_history",
        "funding_info": {
            "status": "success", "symbol": "NVDAUSDT",
            "funding_rate_cap": 0.02, "funding_rate_floor": -0.02,
            "funding_interval_hours": 8,
            "source": "binance_public_funding_info",
            "observed_at_ms": 1800000000000,
        },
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
        isolated_margin=50,
        taker_fee_rate=0.01,
        funding_rate=0.02,
        funding_periods=100,
    )
    assert result["status"] == "success"
    assert result["allowed"] is False
    assert "fees_and_funding_consume_margin" in result["breaches"]


@pytest.mark.parametrize("overrides", [
    {"margin_tier_source": "private_account_endpoint"},
    {"contract_rules_source": "private_account_endpoint"},
    {"contract_rules_as_of_ms": 1},
    {"fee_source": ""},
    {"funding_source": "private_account_endpoint"},
    {"margin_tier_as_of_ms": 1},
    {"fee_as_of_ms": 1},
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


def _contract_info(**overrides):
    payload = {
        "e": "contractInfo",
        "E": 1800000000000,
        "s": "NVDAUSDT",
        "ct": "TRADIFI_PERPETUAL",
        "cs": "TRADING",
        "st": 1,
        "bks": [
            {"bs": 1, "bnf": "0", "bnc": "5000", "mmr": "0.01", "mi": "1", "ma": "50", "cf": "ignored"},
            {"bs": 2, "bnf": "5000", "bnc": "10000", "mmr": "0.015", "mi": "1", "ma": "25", "cf": "ignored"},
        ],
    }
    payload.update(overrides)
    return payload


def test_public_contract_info_builds_conservative_margin_tiers_without_private_api():
    payload = _contract_info()
    result = build_conservative_tiers_from_contract_info(
        payload, symbol="NVDAUSDT", underlying_type="EQUITY", notional=1000,
        now_ms=1800000000100, max_age_ms=5000,
    )
    assert result["status"] == "success"
    assert result["tiers"] == [{
        "max_notional": None,
        "initial_margin_rate": 0.02,
        "maintenance_margin_rate": 0.015,
        "maintenance_amount": 0.0,
    }]
    assert result["auxiliary_cf_used"] is False
    assert result["automatic_trading_allowed"] is False


def test_public_contract_info_uses_next_bracket_at_exact_boundary():
    result = build_conservative_tiers_from_contract_info(
        _contract_info(), symbol="NVDAUSDT", underlying_type="EQUITY", notional=5000,
        now_ms=1800000000100, max_age_ms=5000,
    )
    assert result["status"] == "success"
    assert result["current_bracket_max_leverage"] == 25


@pytest.mark.parametrize("changes,notional,now,age", [
    ({"ct": "CURRENT_QUARTER"}, 1000, 1800000000100, 5000),
    ({"cs": "PAUSED"}, 1000, 1800000000100, 5000),
    ({"bks": []}, 1000, 1800000000100, 5000),
    ({}, 1000, 1800000010000, 5000),
    ({}, 20000, 1800000000100, 5000),
])
def test_public_contract_info_missing_or_stale_brackets_fail_closed(changes, notional, now, age):
    result = build_conservative_tiers_from_contract_info(
        _contract_info(**changes), symbol="NVDAUSDT", underlying_type="EQUITY",
        notional=notional, now_ms=now, max_age_ms=age,
    )
    assert result["status"] == "rejected"
    assert result["allowed"] is False


def test_public_contract_info_rejects_overlapping_brackets():
    payload = _contract_info()
    payload["bks"][1]["bnf"] = "4000"
    result = build_conservative_tiers_from_contract_info(
        payload, symbol="NVDAUSDT", underlying_type="EQUITY", notional=1000,
        now_ms=1800000000100, max_age_ms=5000,
    )
    assert result["status"] == "rejected"


def test_public_contract_info_without_usdm_symbol_type_is_rejected():
    payload = _contract_info()
    payload.pop("st")
    result = build_conservative_tiers_from_contract_info(
        payload, symbol="NVDAUSDT", underlying_type="EQUITY", notional=1000,
        now_ms=1800000000100, max_age_ms=5000,
    )
    assert result["status"] == "rejected"
    assert "USD-M" in result["reason"]


def test_public_funding_info_normalizes_per_contract_cap_floor_and_interval():
    result = normalize_funding_info(
        [{
            "symbol": "NVDAUSDT",
            "adjustedFundingRateCap": "0.02",
            "adjustedFundingRateFloor": "-0.02",
            "fundingIntervalHours": 8,
            "disclaimer": False,
        }],
        symbol="NVDAUSDT",
        observed_at_ms=1800000000000,
    )
    assert result["status"] == "success"
    assert result["funding_rate_cap"] == 0.02
    assert result["funding_rate_floor"] == -0.02
    assert result["funding_interval_hours"] == 8
    assert result["source"] == "binance_public_funding_info"


@pytest.mark.parametrize("payload", [
    [{"symbol": "OTHERUSDT", "adjustedFundingRateCap": "0.02",
      "adjustedFundingRateFloor": "-0.02", "fundingIntervalHours": 8}],
    [{"symbol": "NVDAUSDT", "adjustedFundingRateCap": "0.02",
      "adjustedFundingRateFloor": "-0.02", "fundingIntervalHours": 0}],
    [{"symbol": "NVDAUSDT", "adjustedFundingRateCap": "-0.02",
      "adjustedFundingRateFloor": "-0.02", "fundingIntervalHours": 8}],
    [{"symbol": "NVDAUSDT", "adjustedFundingRateCap": "0.03",
      "adjustedFundingRateFloor": "-0.02", "fundingIntervalHours": 8}],
    [{"symbol": "NVDAUSDT", "adjustedFundingRateCap": "0.02",
      "adjustedFundingRateFloor": "-0.02", "fundingIntervalHours": 2}],
])
def test_public_funding_info_invalid_records_fail_closed(payload):
    result = normalize_funding_info(
        payload, symbol="NVDAUSDT", observed_at_ms=1800000000000,
    )
    assert result["status"] == "rejected"
    assert result["automatic_trading_allowed"] is False


def test_risk_model_rejects_missing_stale_or_over_cap_funding_info():
    assert _risk(funding_info=None)["status"] == "rejected"
    stale = {
        "status": "success", "symbol": "NVDAUSDT",
        "funding_rate_cap": 0.02, "funding_rate_floor": -0.02,
        "funding_interval_hours": 8, "source": "binance_public_funding_info",
        "observed_at_ms": 1,
    }
    assert _risk(funding_info=stale)["status"] == "rejected"
    assert _risk(funding_rate=0.03)["status"] == "rejected"


def test_project_leverage_cap_is_lower_than_exchange_maximum():
    result = _risk()
    assert result["exchange_max_leverage"] == 10
    assert result["project_max_leverage"] == 3
    assert result["leverage"] == 2
    assert result["status"] == "success"


def test_explicit_manual_project_cap_can_exceed_default_three_x_but_not_exchange_tier():
    # The default policy remains 3x. A higher project cap is an explicit
    # operator configuration, and still cannot exceed the public exchange tier.
    result = _risk(
        leverage=4,
        isolated_margin=25,
        project_max_leverage=5,
    )
    assert result["status"] == "success"
    assert result["allowed"] is False  # research calculator never grants entry permission
    assert result["project_max_leverage"] == 5
    assert result["exchange_max_leverage"] == 10
    assert result["leverage"] == 4
    assert result["automatic_trading_allowed"] is False
    assert result["paper_only"] is True


def test_requested_leverage_above_project_or_exchange_tier_is_rejected():
    assert _risk(leverage=4)["status"] == "rejected"
    tighter_tier = [{
        "max_notional": None,
        "initial_margin_rate": 0.5,
        "maintenance_margin_rate": 0.05,
        "maintenance_amount": 0,
    }]
    assert _risk(leverage=3, margin_tiers=tighter_tier)["status"] == "rejected"


def test_margin_must_cover_the_declared_leverage_not_just_exchange_minimum():
    result = _risk(isolated_margin=20, leverage=2)
    assert result["status"] == "rejected"
    assert "below the amount required" in result["reason"]


def test_risk_model_rejects_cross_currency_margin_and_settlement_without_fx():
    result = _risk(margin_currency="USDT", settlement_currency="USDC")
    assert result["status"] == "rejected"
    assert "cross-currency" in result["reason"]
    assert result["automatic_trading_allowed"] is False


def test_market_take_bound_limits_stressed_taker_exit_slippage():
    result = _risk(exit_slippage_fraction=0.31, market_take_bound=0.3)
    assert result["status"] == "rejected"
    assert "marketTakeBound" in result["reason"]


def test_public_funding_info_accepts_four_hour_or_eight_hour_contract_interval():
    payload = [{
        "symbol": "NVDAUSDT",
        "adjustedFundingRateCap": "0.005",
        "adjustedFundingRateFloor": "-0.005",
        "fundingIntervalHours": 4,
    }]
    result = normalize_funding_info(
        payload, symbol="NVDAUSDT", observed_at_ms=1800000000000,
    )
    assert result["status"] == "success"
    assert result["funding_interval_hours"] == 4
    assert result["funding_rate_cap"] == 0.005


def test_published_fee_schedule_must_match_settlement_currency():
    usdt = _risk(
        fee_source="binance_published_tradfi_fee_schedule_usdt",
        settlement_currency="USDT",
    )
    usdc = _risk(
        fee_source="binance_published_tradfi_fee_schedule_usdc",
        margin_currency="USDC", settlement_currency="USDC",
    )
    usd1 = _risk(
        fee_source="binance_published_tradfi_fee_schedule_usdc",
        margin_currency="USD1", settlement_currency="USD1",
    )
    assert usdt["status"] == "success"
    assert usdc["status"] == "success"
    assert usd1["status"] == "success"
    assert _risk(
        fee_source="binance_published_tradfi_fee_schedule_usdt",
        margin_currency="USDC", settlement_currency="USDC",
    )["status"] == "rejected"
