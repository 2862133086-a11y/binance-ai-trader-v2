import json
from unittest.mock import patch

import pytest

from backend.market_data.alpaca_stocks import (
    AlpacaMarketDataError, AlpacaStockDataProvider, AlpacaStockWebSocket,
    validate_stock_symbol,
)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def read(self):
        return json.dumps(self.payload).encode()


def provider(opener):
    return AlpacaStockDataProvider("key-test", "secret-test", opener=opener)


def test_symbol_normalization_and_validation():
    assert validate_stock_symbol(" aapl ") == "AAPL"
    for symbol in ("", "AAPL/XYZ", "A" * 20, None):
        with pytest.raises(ValueError):
            validate_stock_symbol(symbol)


def test_latest_trade_uses_exchange_timestamp_and_market_data_host():
    payload = {"symbol": "AAPL", "trade": {
        "p": 225.5, "s": 10, "t": "2026-12-25T15:30:00Z",
    }}
    def opener(request, timeout):
        assert request.full_url.startswith("https://data.alpaca.markets/")
        assert request.get_header("Apca-api-key-id") == "key-test"
        return FakeResponse(payload)
    result = provider(opener).get_latest_trade("aapl")
    assert result["symbol"] == "AAPL"
    assert result["price"] == 225.5
    assert result["timestamp_kind"] == "exchange"
    assert result["asset_class"] == "us_equity"


def test_latest_trade_rejects_boolean_price():
    payload = {"symbol": "AAPL", "trade": {
        "p": True, "s": 10, "t": "2026-12-25T15:30:00Z",
    }}
    with pytest.raises(AlpacaMarketDataError):
        provider(lambda *args, **kwargs: FakeResponse(payload)).get_latest_trade("AAPL")


def test_latest_quote_rejects_crossed_market():
    payload = {"symbol": "AAPL", "quote": {
        "bp": 101, "ap": 100, "bs": 1, "as": 1,
        "t": "2026-12-25T15:30:00Z",
    }}
    with pytest.raises(AlpacaMarketDataError):
        provider(lambda *args, **kwargs: FakeResponse(payload)).get_latest_quote("AAPL")


def test_get_bars_normalizes_and_validates_order():
    payload = {"bars": {"AAPL": [
        {"t": "2026-12-25T15:30:00Z", "o": 10, "h": 12, "l": 9, "c": 11, "v": 100},
        {"t": "2026-12-25T15:31:00Z", "o": 11, "h": 12, "l": 10, "c": 11.5, "v": 120},
    ]}, "next_page_token": None}
    result = provider(lambda *args, **kwargs: FakeResponse(payload)).get_bars(
        ["AAPL"], start="2026-12-25T15:30:00Z"
    )
    assert [row["close"] for row in result["AAPL"]] == [11.0, 11.5]
    assert result["AAPL"][0]["source"] == "alpaca_iex"


def test_get_bars_rejects_out_of_order_data():
    payload = {"bars": {"AAPL": [
        {"t": "2026-12-25T15:31:00Z", "o": 10, "h": 12, "l": 9, "c": 11, "v": 100},
        {"t": "2026-12-25T15:30:00Z", "o": 11, "h": 12, "l": 10, "c": 11.5, "v": 120},
    ]}}
    with pytest.raises(AlpacaMarketDataError):
        provider(lambda *args, **kwargs: FakeResponse(payload)).get_bars(
            ["AAPL"], start="2026-12-25T15:30:00Z"
        )


def test_batch_latest_quotes_returns_explicit_missing_symbols():
    payload = {"quotes": {
        "SPY": {"bp": 600.0, "ap": 600.2, "bs": 10, "as": 12,
                "t": "2026-12-25T15:30:00Z"}
    }}
    result = provider(lambda *args, **kwargs: FakeResponse(payload)).get_latest_quotes(
        ["SPY", "QQQ"]
    )
    assert result["asset_class"] == "us_equity"
    assert result["quotes"][0]["status"] == "success"
    assert result["quotes"][1]["status"] == "missing"


def test_websocket_event_normalization():
    event = AlpacaStockWebSocket._parse_event({
        "T": "t", "S": "AAPL", "p": 225.5, "s": 3,
        "t": "2026-12-25T15:30:00Z",
    }, received_at_ms=1798212600000)
    assert event["event_type"] == "t"
    assert event["price"] == 225.5
    assert event["source"] == "alpaca_iex"


def test_websocket_rejects_crossed_quote():
    with pytest.raises(ValueError):
        AlpacaStockWebSocket._parse_event({
            "T": "q", "S": "AAPL", "bp": 101, "ap": 100,
            "bs": 1, "as": 1, "t": "2026-12-25T15:30:00Z",
        })


def test_websocket_rejects_invalid_quote_sizes():
    with pytest.raises(ValueError):
        AlpacaStockWebSocket._parse_event({
            "T": "q", "S": "AAPL", "bp": 100, "ap": 101,
            "bs": True, "as": 1, "t": "2026-12-25T15:30:00Z",
        })


def test_provider_requires_market_data_credentials_and_supported_feed():
    with pytest.raises(ValueError):
        AlpacaStockDataProvider("", "secret")
    with pytest.raises(ValueError):
        AlpacaStockDataProvider("key", "secret", feed="unknown")
