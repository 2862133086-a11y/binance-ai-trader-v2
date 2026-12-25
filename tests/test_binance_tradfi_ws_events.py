import json

import pytest

from backend.market_data.binance_tradfi_ws_events import (
    TradFiWebSocketEventError,
    parse_market_event,
)


def test_parses_combined_book_ticker_event():
    raw = json.dumps({
        "stream": "nvdausdt@bookTicker",
        "data": {"e": "bookTicker", "E": 1800000000000, "s": "NVDAUSDT",
                 "b": "100", "B": "2", "a": "100.1", "A": "3"},
    })
    result = parse_market_event(raw, expected_symbol="NVDAUSDT")
    assert result["event_type"] == "bookTicker"
    assert result["bid_price"] == "100"
    assert result["ask_price"] == "100.1"


def test_rejects_websocket_symbol_mismatch():
    raw = json.dumps({"e": "aggTrade", "E": 1800000000000, "s": "METAUSDT",
                      "p": "100", "q": "1", "a": 5, "T": 1800000000000})
    with pytest.raises(TradFiWebSocketEventError, match="symbol mismatch"):
        parse_market_event(raw, expected_symbol="NVDAUSDT")


def test_rejects_crossed_book_ticker():
    raw = json.dumps({"e": "bookTicker", "E": 1800000000000, "s": "NVDAUSDT",
                      "b": "101", "B": "2", "a": "100", "A": "3"})
    with pytest.raises(TradFiWebSocketEventError, match="crossed"):
        parse_market_event(raw, expected_symbol="NVDAUSDT")


def test_validates_depth_update_sequence_and_levels():
    raw = json.dumps({"e": "depthUpdate", "E": 1800000000000, "s": "NVDAUSDT",
                      "U": 10, "u": 12, "b": [["100", "2"]], "a": [["101", "3"]]})
    result = parse_market_event(raw, expected_symbol="NVDAUSDT")
    assert result["first_update_id"] == 10
    assert result["final_update_id"] == 12


def test_rejects_reversed_depth_sequence():
    raw = json.dumps({"e": "depthUpdate", "E": 1800000000000, "s": "NVDAUSDT",
                      "U": 12, "u": 10, "b": [], "a": []})
    with pytest.raises(TradFiWebSocketEventError, match="reversed"):
        parse_market_event(raw, expected_symbol="NVDAUSDT")


def test_parses_mark_price_event():
    raw = json.dumps({"e": "markPriceUpdate", "E": 1800000000000, "s": "NVDAUSDT",
                      "p": "100", "i": "99.9", "r": "-0.0001", "T": 1800000280000})
    result = parse_market_event(raw, expected_symbol="NVDAUSDT")
    assert result["mark_price"] == "100"
    assert result["funding_rate"] == "-0.0001"
