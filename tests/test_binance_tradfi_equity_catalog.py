import json
from pathlib import Path

import pytest

from backend.market_data.binance_tradfi_equity_catalog import (
    build_catalog_snapshot,
    discover_listed_equity_perpetuals,
    discover_usdm_individual_stock_perpetuals,
    discover_usdc_individual_stock_perpetuals,
)


def _record(**overrides):
    value = {
        "symbol": "NVDAUSDT",
        "pair": "NVDAUSDT",
        "contractType": "TRADIFI_PERPETUAL",
        "status": "TRADING",
        "baseAsset": "NVDA",
        "quoteAsset": "USDT",
        "marginAsset": "USDT",
        "liquidationFee": "0.010000",
        "marketTakeBound": "0.30",
        "underlyingType": "EQUITY",
        "underlyingSubType": ["COMMON_STOCK"],
        "onboardDate": 1760000000000,
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
    }
    value.update(overrides)
    return value


def test_discovers_stock_candidate_but_marks_classification_unverified():
    found = discover_listed_equity_perpetuals({"symbols": [_record()]})
    assert len(found) == 1
    assert found[0].symbol == "NVDAUSDT"
    assert found[0].margin_asset == "USDT"
    assert found[0].settlement_asset == "USDT"
    assert found[0].settlement_asset_source == "binance_usdm_marginAsset_semantics"
    assert found[0].liquidation_fee_rate == "0.010000"
    assert found[0].market_take_bound == "0.30"
    assert found[0].tradable is True
    assert found[0].classification_evidence == "candidate_only_live_value_unverified"


@pytest.mark.parametrize("overrides", [
    {"underlyingType": "ETF"},
    {"underlyingSubType": ["ETF"]},
    {"underlyingType": None},
    {"underlyingSubType": []},
    {"underlyingSubType": None},
    {"filters": []},
    {"marginAsset": ""},
])
def test_rejects_nontradfi_nontrading_or_ambiguous_products(overrides):
    assert discover_listed_equity_perpetuals({"symbols": [_record(**overrides)]}) == ()


def test_deduplicates_and_sorts_symbols():
    found = discover_listed_equity_perpetuals({
        "symbols": [_record(symbol="TSLAUSDT"), _record(), _record()]
    })
    assert [x.symbol for x in found] == ["NVDAUSDT", "TSLAUSDT"]


def test_missing_symbols_payload_fails_closed():
    with pytest.raises(ValueError):
        discover_listed_equity_perpetuals({})


def test_snapshot_is_discovery_only_and_never_enables_orders():
    snapshot = build_catalog_snapshot({"symbols": [_record()]}, observed_at_ms=1760000000000)
    assert snapshot["count"] == 1
    assert snapshot["automatic_trading_allowed"] is False


def test_snapshot_rejects_invalid_timestamp():
    with pytest.raises(ValueError):
        build_catalog_snapshot({"symbols": []}, observed_at_ms=0)


def test_nontrading_stock_candidate_is_retained_for_catalog_audit_not_trading():
    found = discover_listed_equity_perpetuals({
        "symbols": [_record(status="PENDING_TRADING")]
    })
    assert len(found) == 1
    assert found[0].tradable is False
    snapshot = build_catalog_snapshot(
        {"symbols": [_record(status="PENDING_TRADING")]},
        observed_at_ms=1760000000000,
    )
    assert snapshot["symbols"][0]["status"] == "PENDING_TRADING"
    assert snapshot["symbols"][0]["tradable"] is False
    assert snapshot["automatic_trading_allowed"] is False


def test_official_documentation_schema_fixture_is_not_misclassified_as_stock():
    fixture_path = Path(__file__).parent / "fixtures" / (
        "binance_fapi_exchange_info_official_docs_example.json"
    )
    payload = json.loads(fixture_path.read_text(encoding="utf-8"))
    snapshot = build_catalog_snapshot(payload, observed_at_ms=1800000000000)
    assert payload["symbols"][0]["underlyingType"] == "COIN"
    assert payload["symbols"][0]["underlyingSubType"] == ["STORAGE"]
    assert snapshot["count"] == 0
    assert snapshot["classification_values_verified"] is False
    assert snapshot["automatic_trading_allowed"] is False


def test_snapshot_keeps_all_tradfi_contracts_for_catalog_change_audit():
    payload = {
        "symbols": [
            _record(),
            _record(symbol="ETFUSDT", baseAsset="ETF", underlyingType="ETF",
                    underlyingSubType=["ETF"]),
            _record(symbol="UNKNOWNUSDT", baseAsset="UNKNOWN",
                    underlyingType="UNKNOWN", underlyingSubType=["UNKNOWN"]),
            _record(symbol="NEWTYPEUSDT", baseAsset="NEWTYPE",
                    contractType="FUTURE", underlyingType="UNKNOWN",
                    underlyingSubType=["UNKNOWN"]),
        ]
    }
    snapshot = build_catalog_snapshot(payload, observed_at_ms=1800000000000)
    assert snapshot["count"] == 4
    assert snapshot["candidate_count"] == 1
    assert snapshot["symbols"][0]["settlement_asset"] == "USDT"
    assert snapshot["symbols"][0]["settlement_asset_verified"] is True
    assert snapshot["automatic_trading_allowed"] is False


def test_standard_perpetual_contract_type_can_be_a_noncoin_equity_candidate():
    found = discover_listed_equity_perpetuals({
        "symbols": [_record(contractType="PERPETUAL")]
    })
    assert len(found) == 1
    assert found[0].contract_type == "PERPETUAL"
    assert found[0].classification_evidence == "candidate_only_live_value_unverified"


def test_discovers_usdt_and_usdc_stock_contracts_without_cross_currency_mixing():
    usdt = _record()
    usdc = _record(
        symbol="NVDAUSDC", pair="NVDAUSDC",
        quoteAsset="USDC", marginAsset="USDC",
    )
    mismatched = _record(
        symbol="BADUSDC", pair="BADUSDC",
        quoteAsset="USDC", marginAsset="USDT",
    )
    payload = {"symbols": [usdt, usdc, mismatched]}

    all_supported = discover_usdm_individual_stock_perpetuals(payload)
    assert [item.symbol for item in all_supported] == ["NVDAUSDC", "NVDAUSDT"]
    assert [item.settlement_asset for item in all_supported] == ["USDC", "USDT"]
    assert [item.symbol for item in discover_usdc_individual_stock_perpetuals(payload)] == [
        "NVDAUSDC",
    ]


def test_supported_settlement_asset_allowlist_rejects_unknown_or_ambiguous_currency():
    with pytest.raises(ValueError, match="USDT and/or USDC"):
        discover_usdm_individual_stock_perpetuals(
            {"symbols": [_record()]}, settlement_assets=("USD",),
        )
    with pytest.raises(ValueError, match="USDT and/or USDC"):
        discover_usdm_individual_stock_perpetuals(
            {"symbols": [_record()]}, settlement_assets=("USDT", "USDT "),
        )
