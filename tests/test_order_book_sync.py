import pytest

from backend.market_data.order_book_sync import FuturesOrderBookSynchronizer


def event(first, final, previous, bids=None, asks=None):
    return {
        "s": "BTCUSDT",
        "U": first,
        "u": final,
        "pu": previous,
        "b": bids or [],
        "a": asks or [],
    }


def snapshot(update_id=100):
    return {
        "lastUpdateId": update_id,
        "bids": [["100.00", "2"], ["99.00", "3"]],
        "asks": [["101.00", "4"], ["102.00", "5"]],
    }


def test_buffers_events_then_bridges_snapshot_and_applies_updates():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    assert book.add_event(event(101, 102, 100, [["100.00", "1.5"]]))["status"] == "buffered"
    result = book.load_snapshot(snapshot())
    assert result["status"] == "synchronized"
    assert result["last_update_id"] == 102

    result = book.add_event(event(103, 104, 102, [["100.00", "0"], ["99.5", "7"]], [["101.00", "0"]]))
    assert result["status"] == "updated"
    data = book.snapshot()
    assert data["last_update_id"] == 104
    assert data["bids"] == [["99.5", "7"], ["99.00", "3"]]
    assert data["asks"] == [["102.00", "5"]]


def test_ignores_stale_events_without_mutating_book():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    result = book.add_event(event(90, 100, 99, [["100.00", "99"]]))
    assert result["status"] == "stale"
    assert book.snapshot()["bids"][0] == ["100.00", "2"]


def test_sequence_gap_invalidates_book_until_new_snapshot():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    result = book.add_event(event(103, 104, 101, [["100.00", "1"]]))
    assert result["status"] == "gap"
    assert book.snapshot()["status"] == "error"
    assert book.add_event(event(105, 106, 104))["status"] == "buffered"
    assert book.load_snapshot(snapshot(104))["status"] == "synchronized"
    assert book.snapshot()["last_update_id"] == 106


def test_snapshot_buffer_must_bridge_without_sequence_gap():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.add_event(event(103, 104, 102))
    result = book.load_snapshot(snapshot(100))
    assert result["status"] == "gap"
    assert book.snapshot()["status"] == "error"


def test_buffer_overflow_fails_closed():
    book = FuturesOrderBookSynchronizer("BTCUSDT", max_buffer=1)
    assert book.add_event(event(101, 102, 100))["status"] == "buffered"
    result = book.add_event(event(103, 104, 102))
    assert result["status"] == "error"
    assert "溢出" in result["message"]
    assert book.load_snapshot(snapshot())["status"] == "synchronized"


@pytest.mark.parametrize(
    "bad_event",
    [
        {"s": "ETHUSDT", "U": 1, "u": 2, "pu": 0, "b": [], "a": []},
        {"s": "BTCUSDT", "U": True, "u": 2, "pu": 1, "b": [], "a": []},
        {"s": "BTCUSDT", "U": 3, "u": 2, "pu": 1, "b": [], "a": []},
        {"s": "BTCUSDT", "U": 1, "u": 2, "pu": 0, "b": [["NaN", "1"]], "a": []},
        {"s": "BTCUSDT", "U": 1, "u": 2, "pu": 0, "b": [["1", "-1"]], "a": []},
    ],
)
def test_invalid_events_are_rejected(bad_event):
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    assert book.add_event(bad_event)["status"] == "error"
    assert book.snapshot()["status"] == "error"


def test_decimal_price_ticks_are_not_merged_by_float_rounding():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    precise = {
        "lastUpdateId": 1,
        "bids": [["0.000000000000000001", "1"], ["0.000000000000000002", "2"]],
        "asks": [["0.000000000000000003", "1"]],
    }
    assert book.load_snapshot(precise)["status"] == "synchronized"
    result = book.snapshot()
    assert len(result["bids"]) == 2
    assert result["bids"][0][0] == "0.000000000000000002"


def test_snapshot_rejects_invalid_depth_parameter():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    assert book.snapshot(depth=True)["status"] == "error"


def test_first_event_after_snapshot_uses_update_range_not_previous_event_id():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot(100))
    # First buffered diff may refer to an event preceding the REST snapshot;
    # U/u range, not pu, is the bridge condition for the first event.
    result = book.add_event(event(100, 102, 99, [["100.00", "1"]]))
    assert result["status"] == "updated"
    assert book.snapshot()["last_update_id"] == 102


def test_crossed_snapshot_is_rejected_and_book_stays_unavailable():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    crossed = {
        "lastUpdateId": 10,
        "bids": [["102", "1"]],
        "asks": [["101", "1"]],
    }
    result = book.load_snapshot(crossed)
    assert result["status"] == "gap"
    assert book.snapshot()["status"] == "error"


def test_crossed_diff_update_invalidates_previously_synchronized_book():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    result = book.add_event(event(101, 102, 100, [["102", "1"]]))
    assert result["status"] == "gap"
    assert book.snapshot()["status"] == "error"


def test_snapshot_exposes_monotonic_age(monkeypatch):
    current = [100.0]
    monkeypatch.setattr("backend.market_data.order_book_sync.time.monotonic", lambda: current[0])
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    current[0] += 1.25
    result = book.snapshot()
    assert result["age_ms"] == 1250


def test_snapshot_atomically_invalidates_when_age_exceeds_limit(monkeypatch):
    current = [50.0]
    monkeypatch.setattr("backend.market_data.order_book_sync.time.monotonic", lambda: current[0])
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    current[0] += 0.25
    stale = book.snapshot(max_age_ms=100)
    assert stale["status"] == "stale"
    assert stale["age_ms"] == 250
    assert book.snapshot()["status"] == "error"


def test_snapshot_preserves_latest_exchange_event_timestamp():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    update = event(101, 102, 100, [["100.00", "1"]])
    update["E"] = 1_800_000_000_123
    assert book.add_event(update)["status"] == "updated"
    result = book.snapshot()
    assert result["timestamp"] == 1_800_000_000_123


def test_snapshot_clears_exchange_timestamp_after_sequence_gap():
    book = FuturesOrderBookSynchronizer("BTCUSDT")
    book.load_snapshot(snapshot())
    update = event(101, 102, 100)
    update["E"] = 1_800_000_000_123
    assert book.add_event(update)["status"] == "updated"
    assert book.snapshot()["timestamp"] == 1_800_000_000_123
    assert book.add_event(event(104, 105, 102))["status"] == "gap"
    assert book.snapshot()["status"] == "error"
