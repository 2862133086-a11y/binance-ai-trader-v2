import pytest

from backend.market_data.binance_tradfi_market_data import (
    TradFiMarketDataState,
    build_tradfi_stream_plan,
    normalize_book_ticker_event,
    normalize_mark_price_event,
)


def mark_event(**changes):
    payload = {
        "e": "markPriceUpdate",
        "E": 1800000000000,
        "s": "NVDAUSDT",
        "p": "100.10",
        "i": "100.00",
        "r": "-0.0001",
        "T": 1800003600000,
        "st": 1,
    }
    payload.update(changes)
    return payload


def book_event(**changes):
    payload = {
        "e": "bookTicker",
        "u": 100,
        "E": 1800000000000,
        "T": 1800000000000,
        "s": "NVDAUSDT",
        "b": "100.00",
        "B": "10",
        "a": "100.10",
        "A": "12",
        "st": 1,
    }
    payload.update(changes)
    return payload


def depth_event(**changes):
    payload = {
        "e": "depthUpdate", "E": 1800000000000, "T": 1800000000000,
        "s": "NVDAUSDT", "U": 99, "u": 101, "pu": 98,
        "b": [["100.00", "3"]],
        "a": [["100.10", "3"]], "st": 1,
    }
    payload.update(changes)
    return payload


def populate_depth(state):
    state.set_connected("public", True)
    assert state.ingest_depth_event(depth_event()) is True
    assert state.apply_depth_snapshot("NVDAUSDT", {
        "lastUpdateId": 100,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["100.10", "4"], ["101.00", "5"]],
    }) is True


def session_event(**changes):
    payload = {
        "e": "EquityUpdate",
        "E": 1800000000000,
        "t": 1799999940000,
        "T": 1800003600000,
        "S": "REGULAR",
    }
    payload.update(changes)
    return payload


def test_stream_plan_uses_separate_routed_market_and_public_endpoints():
    plan = build_tradfi_stream_plan(["NVDAUSDT", "MSTRUSDT"])
    assert plan["market"]["url"] == "wss://fstream.binance.com/market/stream"
    assert plan["public"]["url"] == "wss://fstream.binance.com/public/stream"
    assert plan["market"]["streams"] == [
        "tradingSession", "mstrusdt@markPrice@1s", "nvdausdt@markPrice@1s",
    ]
    assert plan["public"]["streams"] == [
        "mstrusdt@bookTicker", "mstrusdt@depth@100ms",
        "nvdausdt@bookTicker", "nvdausdt@depth@100ms",
    ]
    assert plan["authenticated"] is False
    assert plan["trading_authorized"] is False


def test_stream_plan_rejects_empty_or_non_usdt_symbols():
    for symbols in ([], ["BTCUSD"], ["nvdausdt"], ["NVDAUSDT", ""]):
        with pytest.raises(ValueError):
            build_tradfi_stream_plan(symbols)


def test_mark_price_event_normalizes_official_fields_and_negative_funding():
    normalized = normalize_mark_price_event(
        mark_event(), allowed_symbols={"NVDAUSDT"},
    )
    assert normalized["source"] == "binance_usdm_premium_index"
    assert normalized["markPrice"] == "100.10"
    assert normalized["indexPrice"] == "100.00"
    assert normalized["fundingRate"] == "-0.0001"


@pytest.mark.parametrize("changes", [
    {"e": "unknown"},
    {"s": "BTCUSDT"},
    {"st": 2},
    {"st": True},
    {"p": "NaN"},
    {"i": "0"},
    {"E": True},
])
def test_invalid_or_unverified_mark_event_fails_closed(changes):
    with pytest.raises(ValueError):
        normalize_mark_price_event(
            mark_event(**changes), allowed_symbols={"NVDAUSDT"},
        )


def test_book_ticker_normalizes_and_rejects_crossed_or_unverified_book():
    normalized = normalize_book_ticker_event(
        book_event(), allowed_symbols={"NVDAUSDT"},
    )
    assert normalized["source"] == "binance_usdm_book_ticker"
    assert normalized["update_id"] == 100
    assert normalized["bidPrice"] == "100.00"
    assert normalized["askQty"] == "12"

    with pytest.raises(ValueError, match="below bid"):
        normalize_book_ticker_event(
            book_event(a="99.00"), allowed_symbols={"NVDAUSDT"},
        )
    with pytest.raises(ValueError):
        normalize_book_ticker_event(
            book_event(st=2), allowed_symbols={"NVDAUSDT"},
        )
    with pytest.raises(ValueError):
        normalize_book_ticker_event(
            book_event(B="-1"), allowed_symbols={"NVDAUSDT"},
        )


def test_state_requires_both_channels_and_all_three_fresh_event_types():
    state = TradFiMarketDataState(["NVDAUSDT"])
    state.set_connected("market", True)
    state.set_connected("public", True)
    assert state.snapshot("NVDAUSDT")["ready"] is False

    assert state.ingest_mark_price(mark_event()) is True
    assert state.ingest_book_ticker(book_event()) is True
    assert state.snapshot("NVDAUSDT")["ready"] is False

    assert state.ingest_trading_session(session_event()) is True
    assert state.ingest_depth_event(depth_event()) is True
    assert state.apply_depth_snapshot("NVDAUSDT", {
        "lastUpdateId": 100,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["100.10", "4"], ["101.00", "5"]],
    }) is True
    snapshot = state.snapshot("NVDAUSDT")
    assert snapshot["ready"] is True
    assert snapshot["mark"]["markPrice"] == "100.10"
    assert snapshot["book"]["update_id"] == 100
    assert snapshot["session"]["S"] == "REGULAR"
    assert snapshot["automatic_trading_allowed"] is False
    assert snapshot["paper_only"] is True


def test_state_rejects_out_of_order_events_and_duplicate_book_updates():
    state = TradFiMarketDataState(["NVDAUSDT"])
    assert state.ingest_mark_price(mark_event(E=1800000000002)) is True
    assert state.ingest_mark_price(mark_event(E=1800000000001)) is False
    assert state.ingest_book_ticker(book_event(u=101)) is True
    assert state.ingest_book_ticker(book_event(u=101, b="99.00")) is False
    assert state.snapshot("NVDAUSDT")["book"]["bidPrice"] == "100.00"


def test_disconnect_quarantines_channel_state_until_repopulation():
    state = TradFiMarketDataState(["NVDAUSDT"])
    state.set_connected("market", True)
    state.set_connected("public", True)
    state.ingest_mark_price(mark_event())
    state.ingest_book_ticker(book_event())
    state.ingest_trading_session(session_event())
    state.ingest_depth_event(depth_event())
    assert state.apply_depth_snapshot("NVDAUSDT", {
        "lastUpdateId": 100,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["100.10", "4"], ["101.00", "5"]],
    }) is True
    assert state.snapshot("NVDAUSDT")["ready"] is True

    state.set_connected("market", False)
    snapshot = state.snapshot("NVDAUSDT")
    assert snapshot["ready"] is False
    assert snapshot["mark"] is None
    assert snapshot["session"] is None
    assert snapshot["book"] is not None


def test_state_rejects_symbols_outside_explicit_allowlist():
    state = TradFiMarketDataState(["NVDAUSDT"])
    with pytest.raises(ValueError):
        state.snapshot("MSTRUSDT")
    with pytest.raises(ValueError):
        state.ingest_mark_price(mark_event(s="MSTRUSDT"))


def test_runtime_builds_exact_routed_urls_and_dispatches_combined_events():
    from json import dumps

    from backend.market_data.binance_tradfi_market_data import TradFiWebSocketRuntime

    runtime = TradFiWebSocketRuntime(["NVDAUSDT"])
    assert runtime._url("market") == (
        "wss://fstream.binance.com/market/stream"
        "?streams=tradingSession/nvdausdt@markPrice@1s"
    )
    assert runtime._url("public") == (
        "wss://fstream.binance.com/public/stream"
        "?streams=nvdausdt@bookTicker/nvdausdt@depth@100ms"
    )

    runtime.state.set_connected("market", True)
    runtime.state.set_connected("public", True)
    runtime._schedule_depth_sync = lambda _symbol: None
    assert runtime._dispatch_message(
        "market", dumps({"stream": "nvdausdt@markPrice@1s", "data": mark_event()}),
    ) is True
    assert runtime._dispatch_message(
        "public", dumps({"stream": "nvdausdt@bookTicker", "data": book_event()}),
    ) is True
    assert runtime._dispatch_message(
        "market", dumps({"stream": "tradingSession", "data": session_event()}),
    ) is True
    assert runtime._dispatch_message(
        "public", dumps({"stream": "nvdausdt@depth@100ms", "data": depth_event()}),
    ) is True
    assert runtime.state.apply_depth_snapshot("NVDAUSDT", {
        "lastUpdateId": 100,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["100.10", "4"], ["101.00", "5"]],
    }) is True
    assert runtime.state.snapshot("NVDAUSDT")["ready"] is True


def test_runtime_ignores_wrong_channel_invalid_json_and_unknown_events():
    from json import dumps

    from backend.market_data.binance_tradfi_market_data import TradFiWebSocketRuntime

    runtime = TradFiWebSocketRuntime(["NVDAUSDT"])
    assert runtime._dispatch_message("market", "not-json") is False
    assert runtime._dispatch_message("market", dumps({"data": book_event()})) is False
    assert runtime._dispatch_message("public", dumps({"data": mark_event()})) is False
    with pytest.raises(ValueError):
        runtime._url("private")


def test_late_depth_snapshot_cannot_restore_state_after_disconnect_and_reconnect():
    state = TradFiMarketDataState(["NVDAUSDT"])
    state.set_connected("public", True)
    generation = state.public_generation
    state.set_connected("public", False)
    state.set_connected("public", True)

    accepted = state.apply_depth_snapshot(
        "NVDAUSDT",
        {
            "lastUpdateId": 100,
            "bids": [["100.00", "2"]],
            "asks": [["101.00", "3"]],
        },
        expected_generation=generation,
    )
    assert accepted is False
    assert state.snapshot("NVDAUSDT")["depth"]["ready"] is False


def test_runtime_records_event_to_receive_latency_for_accepted_events():
    from json import dumps

    from backend.market_data.binance_tradfi_market_data import TradFiWebSocketRuntime

    class Metrics:
        def __init__(self):
            self.events = []

        def record_market_data(self, symbol, event_time):
            self.events.append((symbol, event_time))

    metrics = Metrics()
    runtime = TradFiWebSocketRuntime(["NVDAUSDT"], latency_metrics=metrics)
    runtime.state.set_connected("market", True)
    assert runtime._dispatch_message(
        "market", dumps({"data": mark_event()}),
    ) is True
    assert metrics.events == [("NVDAUSDT", 1800000000000)]


def test_usdc_settled_equity_symbol_is_supported_by_read_only_stream_plan():
    plan = build_tradfi_stream_plan(["NVDAUSDC"])
    assert plan["symbols"] == ["NVDAUSDC"]
    assert "nvd ausdc" not in plan["market"]["streams"]
    assert "nvdausdc@markPrice@1s" in plan["market"]["streams"]
    assert "nvdausdc@bookTicker" in plan["public"]["streams"]
    assert plan["authenticated"] is False
    assert plan["trading_authorized"] is False

    state = TradFiMarketDataState(["NVDAUSDC"])
    assert state.ingest_mark_price(
        mark_event(s="NVDAUSDC"),
    ) is True
    assert state.ingest_book_ticker(
        book_event(s="NVDAUSDC"),
    ) is True
    assert state.snapshot("NVDAUSDC")["ready"] is False
    assert state.snapshot("NVDAUSDC")["automatic_trading_allowed"] is False
