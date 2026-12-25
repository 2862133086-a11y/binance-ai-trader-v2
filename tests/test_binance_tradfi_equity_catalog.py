import pytest

from backend.market_data.binance_tradfi_equity_catalog import (
    build_catalog_snapshot,
    discover_listed_equity_perpetuals,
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
        "underlyingType": "STOCK",
        "underlyingSubType": ["COMMON_STOCK"],
        "onboardDate": 1760000000000,
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
    }
    value.update(overrides)
    return value


def test_discovers_currently_trading_individual_stock_perpetual():
    found = discover_listed_equity_perpetuals({"symbols": [_record()]})
    assert len(found) == 1
    assert found[0].symbol == "NVDAUSDT"
    assert found[0].margin_asset == "USDT"


@pytest.mark.parametrize("overrides", [
    {"contractType": "PERPETUAL"},
    {"status": "PENDING_TRADING"},
    {"underlyingType": "ETF"},
    {"underlyingSubType": ["ETF"]},
    {"underlyingType": None},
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
