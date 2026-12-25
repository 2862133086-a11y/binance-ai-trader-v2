import json

import pytest
from pathlib import Path

from backend.market_data.binance_tradfi_catalog_runtime import (
    build_sanitized_live_fixture,
    capture_sanitized_live_fixture,
    refresh_tradfi_catalog,
)
from backend.market_data.binance_tradfi_equity_catalog_store import TradFiCatalogStore


def test_refresh_uses_complete_public_exchange_info_without_authentication(tmp_path):
    payload = {
        "serverTime": 1800000000000,
        "timezone": "UTC",
        "rateLimits": [],
        "exchangeFilters": [],
        "assets": [],
        "symbols": [{
            "symbol": "NVDAUSDT",
            "pair": "NVDAUSDT",
            "contractType": "TRADIFI_PERPETUAL",
            "status": "TRADING",
            "baseAsset": "NVDA",
            "quoteAsset": "USDT",
            "marginAsset": "USDT",
            "underlyingType": "EQUITY",
            "underlyingSubType": ["COMMON_STOCK"],
            "onboardDate": 1760000000000,
            "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
        }]
    }
    requested = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    def opener(url, timeout):
        requested.append((url, timeout))
        return Response()

    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    result = refresh_tradfi_catalog(
        store, opener=opener, clock_ms=lambda: 1800000000000,
    )
    assert requested == [(
        "https://fapi.binance.com/fapi/v1/exchangeInfo", 10,
    )]
    assert result["authenticated"] is False
    assert result["full_directory_request"] is True
    assert result["automatic_trading_allowed"] is False
    assert store.latest_snapshot()["version"] == 1


def test_refresh_rejects_invalid_or_partial_exchange_info_payload(tmp_path):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return b'{"symbols": null}'

    store = TradFiCatalogStore(tmp_path / "catalog.sqlite3")
    try:
        refresh_tradfi_catalog(
            store, opener=lambda *_args, **_kwargs: Response(),
            clock_ms=lambda: 1800000000000,
        )
    except ValueError as error:
        assert "symbols array" in str(error)
    else:
        raise AssertionError("invalid response must be rejected")
    assert store.latest_snapshot() is None


def test_catalog_refresh_systemd_service_is_public_read_only_and_hardened():
    root = Path(__file__).resolve().parents[1]
    service = (root / "deploy/systemd/binance-tradfi-catalog-refresh.service").read_text()
    timer = (root / "deploy/systemd/binance-tradfi-catalog-refresh.timer").read_text()
    assert "binance-market-archive" in service
    assert "fapi/v1/exchangeInfo" in service or "binance_tradfi_catalog_runtime" in service
    assert "NoNewPrivileges=true" in service
    assert "ProtectSystem=strict" in service
    assert "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6" in service
    assert "OnUnitActiveSec=15min" in timer
    assert "Persistent=true" in timer
    assert "TRADE" not in service
    assert "API_KEY" not in service


def test_sanitized_live_fixture_is_deterministic_and_contains_only_public_fields():
    payload = {
        "serverTime": 1800000000000,
        "timezone": "UTC",
        "rateLimits": [],
        "exchangeFilters": [],
        "assets": [],
        "symbols": [{
            "symbol": "NVDAUSDT",
            "contractType": "PERPETUAL",
            "status": "TRADING",
            "baseAsset": "NVDA",
            "quoteAsset": "USDT",
            "marginAsset": "USDT",
            "underlyingType": "EQUITY",
            "underlyingSubType": ["COMMON_STOCK"],
            "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
            "apiKey": "must-not-be-copied",
            "signature": "must-not-be-copied",
        }]
    }
    first = build_sanitized_live_fixture(
        payload, symbols=["NVDAUSDT"], captured_at_ms=1800000000000,
    )
    second = build_sanitized_live_fixture(
        payload, symbols=["NVDAUSDT"], captured_at_ms=1800000000000,
    )
    assert first == second
    assert first["_fixture_provenance"].startswith("sanitized live public")
    assert first["symbols"][0]["underlyingType"] == "EQUITY"
    assert "apiKey" not in first["symbols"][0]
    assert "signature" not in first["symbols"][0]


def test_sanitized_fixture_rejects_missing_symbols_and_invalid_timestamp():
    payload = {
        "serverTime": 1800000000000, "timezone": "UTC",
        "rateLimits": [], "exchangeFilters": [], "assets": [],
        "symbols": [],
    }
    with pytest.raises(ValueError, match="missing requested symbols"):
        build_sanitized_live_fixture(
            payload, symbols=["NVDAUSDT"], captured_at_ms=1800000000000,
        )
    with pytest.raises(ValueError, match="captured_at_ms"):
        build_sanitized_live_fixture(
            payload, symbols=["NVDAUSDT"], captured_at_ms=0,
        )


def test_capture_sanitized_fixture_writes_atomic_reproducible_public_response(tmp_path):
    payload = {
        "serverTime": 1800000000000,
        "timezone": "UTC",
        "rateLimits": [],
        "exchangeFilters": [],
        "assets": [],
        "symbols": [{
            "symbol": "MSTRUSDT",
            "contractType": "TRADIFI_PERPETUAL",
            "status": "TRADING",
            "baseAsset": "MSTR",
            "quoteAsset": "USDT",
            "marginAsset": "USDT",
            "underlyingType": "EQUITY",
            "underlyingSubType": ["COMMON_STOCK"],
            "liquidationFee": "0.01",
            "marketTakeBound": "0.30",
            "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}],
        }]
    }

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    output = tmp_path / "fixtures" / "stock-live.json"
    result = capture_sanitized_live_fixture(
        symbols=["MSTRUSDT"], output_path=str(output),
        opener=lambda *_args, **_kwargs: Response(),
        clock_ms=lambda: 1800000000000,
    )
    fixture = json.loads(output.read_text(encoding="utf-8"))
    assert result["status"] == "fixture_written"
    assert result["authenticated"] is False
    assert fixture["_fixture_provenance"].startswith("sanitized live public")
    assert fixture["symbols"][0]["symbol"] == "MSTRUSDT"
