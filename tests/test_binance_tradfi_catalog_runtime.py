import json

from backend.market_data.binance_tradfi_catalog_runtime import refresh_tradfi_catalog
from backend.market_data.binance_tradfi_equity_catalog_store import TradFiCatalogStore


def test_refresh_uses_complete_public_exchange_info_without_authentication(tmp_path):
    payload = {
        "symbols": [{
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
        assert "incomplete" in str(error)
    else:
        raise AssertionError("invalid response must be rejected")
    assert store.latest_snapshot() is None
