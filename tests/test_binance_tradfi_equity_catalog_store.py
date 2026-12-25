import sqlite3

import pytest

from backend.market_data.binance_tradfi_equity_catalog_store import TradFiCatalogStore


def _contract(symbol="NVDAUSDT", status="TRADING", tick="0.01"):
    return {
        "symbol": symbol,
        "pair": symbol,
        "base_asset": symbol[:-4],
        "quote_asset": "USDT",
        "margin_asset": "USDT",
        "settlement_asset": "USDT",
        "status": status,
        "tradable": status == "TRADING",
        "underlying_type": "STOCK",
        "underlying_subtype": ["COMMON_STOCK"],
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": tick}],
    }


def _snapshot(*contracts):
    return {
        "source": "binance_usdm_exchange_info",
        "contract_type": "BINANCE_USDM_NON_COIN_CANDIDATES",
        "symbols": list(contracts),
        "automatic_trading_allowed": False,
    }


def test_catalog_versions_snapshots_and_detects_pauses_and_updates(tmp_path):
    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    first = store.append_snapshot(
        _snapshot(_contract()), observed_at_ms=1000, complete=True,
    )
    assert first["version"] == 1
    second = store.append_snapshot(
        _snapshot(_contract(status="PAUSED", tick="0.01")),
        observed_at_ms=2000, complete=True,
    )
    assert second["version"] == 2
    assert second["changes"] == [
        {"symbol": "NVDAUSDT", "change_type": "PAUSED_OR_NONTRADING"}
    ]
    third = store.append_snapshot(
        _snapshot(_contract(status="PAUSED", tick="0.02")),
        observed_at_ms=3000, complete=True,
    )
    assert third["changes"] == [
        {"symbol": "NVDAUSDT", "change_type": "UPDATED"}
    ]
    assert store.latest_snapshot()["version"] == 3
    assert [item["change_type"] for item in store.audit_history(symbol="NVDAUSDT")] == [
        "UPDATED", "PAUSED_OR_NONTRADING", "ADDED"
    ]


def test_missing_contract_is_quarantined_and_restoration_is_audited(tmp_path):
    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    store.append_snapshot(_snapshot(_contract()), observed_at_ms=1000, complete=True)
    missing = store.append_snapshot(_snapshot(), observed_at_ms=2000, complete=True)
    assert missing["changes"] == [
        {"symbol": "NVDAUSDT", "change_type": "MISSING"}
    ]
    restored = store.append_snapshot(
        _snapshot(_contract()), observed_at_ms=3000, complete=True,
    )
    assert restored["changes"] == [
        {"symbol": "NVDAUSDT", "change_type": "RESTORED"}
    ]


def test_partial_catalog_response_cannot_mark_contracts_missing(tmp_path):
    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    store.append_snapshot(_snapshot(_contract()), observed_at_ms=1000, complete=True)
    with pytest.raises(ValueError, match="complete authoritative"):
        store.append_snapshot(_snapshot(), observed_at_ms=2000, complete=False)
    assert store.latest_snapshot()["version"] == 1


def test_duplicate_snapshot_is_idempotent(tmp_path):
    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    payload = _snapshot(_contract())
    first = store.append_snapshot(payload, observed_at_ms=1000, complete=True)
    duplicate = store.append_snapshot(payload, observed_at_ms=1000, complete=True)
    assert duplicate["status"] == "duplicate"
    assert duplicate["version"] == first["version"]


def test_snapshot_and_audit_records_are_immutable(tmp_path):
    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    store.append_snapshot(_snapshot(_contract()), observed_at_ms=1000, complete=True)
    with store._connect() as db:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("DELETE FROM tradfi_catalog_snapshots")
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE tradfi_catalog_audit SET change_type='HIDDEN'")
