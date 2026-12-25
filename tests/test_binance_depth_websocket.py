import json
import time

from backend.market_data.binance_depth_websocket import BinanceFuturesDepthWebSocket
from backend.market_data.latency_metrics import LatencyMetrics


def depth_event(first, final, previous, bids=None, asks=None):
    return {
        "e": "depthUpdate",
        "E": int(time.time() * 1000),
        "s": "BTCUSDT",
        "U": first,
        "u": final,
        "pu": previous,
        "b": bids or [],
        "a": asks or [],
    }


def rest_snapshot(update_id=100):
    return {
        "lastUpdateId": update_id,
        "bids": [["100", "2"]],
        "asks": [["101", "3"]],
    }


def join_workers(client):
    for worker in list(client._snapshot_threads.values()):
        worker.join(timeout=2)
        assert not worker.is_alive()


def test_depth_stream_buffers_events_and_publishes_after_snapshot():
    published = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        on_book=published.append,
    )
    result = client.handle_message(json.dumps({
        "stream": "btcusdt@depth@100ms",
        "data": depth_event(101, 102, 100, [["100", "1.5"]]),
    }))
    assert result["status"] == "buffered"
    join_workers(client)
    assert len(published) == 1
    assert published[0]["status"] == "success"
    assert published[0]["last_update_id"] == 102
    assert published[0]["bids"][0] == ["100", "1.5"]


def test_depth_stream_gap_triggers_background_snapshot_recovery():
    published = []
    gaps = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(104),
        on_book=published.append,
        on_gap=gaps.append,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot(100))
    result = client.handle_message(depth_event(103, 104, 102))
    assert result["status"] == "gap"
    join_workers(client)
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "success"
    assert client.synchronizers["BTCUSDT"].last_update_id == 104
    assert gaps[0]["status"] == "sequence_gap"


def test_depth_stream_failed_snapshot_keeps_order_book_unavailable():
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: (_ for _ in ()).throw(RuntimeError("offline")),
        snapshot_retries=0,
    )
    assert client.handle_message(depth_event(101, 102, 100))["status"] == "buffered"
    join_workers(client)
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "error"


def test_depth_stream_rejects_invalid_constructor_settings():
    import pytest

    with pytest.raises(ValueError):
        BinanceFuturesDepthWebSocket([])
    with pytest.raises(ValueError):
        BinanceFuturesDepthWebSocket(["BTCUSDT"], snapshot_retries=6)


def test_depth_stream_ignores_unsubscribed_or_invalid_messages():
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        snapshot_retries=0,
    )
    assert client.handle_message("not-json")["status"] == "ignored"
    assert client.handle_message(depth_event(1, 2, 0) | {"s": "ETHUSDT"})["status"] == "ignored"
    assert client.handle_message({"data": []})["status"] == "ignored"


def test_depth_stream_stale_event_invalidates_book_and_requests_snapshot():
    gaps = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        on_gap=gaps.append,
        snapshot_retries=0,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot())
    stale = depth_event(101, 102, 100)
    stale["E"] = 1
    result = client.handle_message(stale)
    assert result["status"] == "gap"
    join_workers(client)
    assert gaps[0]["status"] == "stale_depth_event"
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "success"


def test_depth_stream_disconnect_invalidates_previously_synchronized_book():
    gaps = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        on_gap=gaps.append,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot())
    client.on_close(None, 1006, "connection lost")
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "error"
    assert gaps[-1]["status"] == "websocket_closed"


def test_depth_stream_error_invalidates_previously_synchronized_book():
    gaps = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        on_gap=gaps.append,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot())
    client.on_error(None, RuntimeError("socket failed"))
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "error"
    assert gaps[-1]["status"] == "websocket_error"


def test_depth_stream_reconnect_fetches_fresh_snapshots_for_all_symbols():
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT", "ETHUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(200),
        snapshot_retries=0,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot(100))
    client.synchronizers["ETHUSDT"].load_snapshot(rest_snapshot(100))
    client.on_close(None, 1006, "network down")
    assert all(
        client.synchronizers[symbol].snapshot()["status"] == "error"
        for symbol in client.symbols
    )
    client.on_open(None)
    join_workers(client)
    assert all(
        client.synchronizers[symbol].snapshot()["last_update_id"] == 200
        for symbol in client.symbols
    )


def test_inflight_snapshot_cannot_restore_book_after_disconnect():
    import threading

    fetch_started = threading.Event()
    release_fetch = threading.Event()

    def delayed_snapshot(symbol):
        fetch_started.set()
        assert release_fetch.wait(timeout=2)
        return rest_snapshot(200)

    published = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=delayed_snapshot,
        on_book=published.append,
        snapshot_retries=0,
    )
    client.on_open(None)
    assert fetch_started.wait(timeout=2)
    client.on_close(None, 1006, "connection lost")
    release_fetch.set()
    join_workers(client)
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "error"
    assert published == []


def test_reconnect_starts_new_snapshot_and_old_worker_cannot_overwrite_it():
    import threading

    first_started = threading.Event()
    release_first = threading.Event()
    second_started = threading.Event()
    calls = []

    def versioned_snapshot(symbol):
        calls.append(1)
        if len(calls) == 1:
            first_started.set()
            assert release_first.wait(timeout=2)
            return rest_snapshot(100)
        second_started.set()
        return rest_snapshot(200)

    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=versioned_snapshot,
        snapshot_retries=0,
    )
    client.on_open(None)
    assert first_started.wait(timeout=2)
    client.on_close(None, 1006, "connection lost")
    client.on_open(None)
    assert second_started.wait(timeout=2)
    release_first.set()
    join_workers(client)
    assert client.synchronizers["BTCUSDT"].snapshot()["last_update_id"] == 200


def test_explicit_stop_invalidates_synchronized_depth_book():
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot())
    assert client.stop()["status"] == "stopping"
    assert client.synchronizers["BTCUSDT"].snapshot()["status"] == "error"


def test_get_book_fails_closed_on_stale_data_and_schedules_snapshot():
    import time

    gaps = []
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(200),
        on_gap=gaps.append,
        max_book_age_ms=100,
        snapshot_retries=0,
    )
    client.synchronizers["BTCUSDT"].load_snapshot(rest_snapshot(100))
    client.connected = True
    time.sleep(0.11)
    stale = client.get_book("BTCUSDT")
    assert stale["status"] == "stale"
    assert gaps[-1]["status"] == "stale_order_book"
    join_workers(client)
    assert client.get_book("BTCUSDT")["last_update_id"] == 200


def test_get_book_rejects_invalid_age_threshold():
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
    )
    assert client.get_book("BTCUSDT", max_age_ms=True)["status"] == "error"



def test_depth_stream_records_event_to_receive_latency():
    metrics = LatencyMetrics()
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: rest_snapshot(),
        snapshot_retries=0,
        latency_metrics=metrics,
    )
    client.handle_message(depth_event(101, 102, 100))
    record = metrics.snapshot()["market_data_event_to_receive"]["BTCUSDT"]
    assert record["count"] == 1
    assert record["p50_ms"] >= 0


def test_depth_snapshot_failure_does_not_forward_provider_exception_text():
    gaps = []
    secret = "https://provider.invalid/path?api_key=top-secret"
    client = BinanceFuturesDepthWebSocket(
        ["BTCUSDT"],
        snapshot_fetcher=lambda symbol: (_ for _ in ()).throw(RuntimeError(secret)),
        snapshot_retries=0,
        on_gap=gaps.append,
    )
    assert client.handle_message(depth_event(101, 102, 100))["status"] == "buffered"
    join_workers(client)
    assert gaps[-1]["status"] == "snapshot_failed"
    assert "top-secret" not in str(gaps)
    assert "provider.invalid" not in str(gaps)
    assert "snapshot_fetch_error:RuntimeError" in gaps[-1]["message"]
