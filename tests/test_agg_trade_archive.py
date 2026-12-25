import json

import pytest

from backend.market_data.agg_trade_archive import AggTradeArchiveStore
from backend.market_data.binance_agg_trade_websocket import BinanceAggTradeArchiveStream


def _event(trade_id, timestamp=None, price="100"):
    return {
        "e": "aggTrade", "E": timestamp or 1_700_000_000_000 + trade_id,
        "s": "BTCUSDT", "a": trade_id, "p": price, "q": "0.1",
        "f": trade_id, "l": trade_id, "T": timestamp or 1_700_000_000_000 + trade_id,
        "m": False, "M": True,
    }


def test_agg_trade_archive_is_idempotent_and_marks_id_gaps(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    first = store.append_events([_event(10), _event(11)])
    assert first["inserted"] == 2
    gap = store.append_events([_event(14)])
    assert gap["id_gap_count"] == 1
    assert gap["id_gap_ranges"] == [[11, 14]]
    duplicate = store.append_events([_event(14)])
    assert duplicate["duplicates"] == 1
    assert store.latest_trade_id("BTCUSDT") == 14
    assert store.verify_integrity()["valid"] is True
    assert store.query_events("BTCUSDT")[-1]["gap_before"] is True



def test_backfill_clears_previously_unresolved_gap_marker(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    store.append_events([_event(10)])
    store.append_events([_event(13)])
    assert store.query_events("BTCUSDT")[-1]["gap_before"] is True
    recovered = store.append_events([_event(11), _event(12)])
    assert recovered["gaps_resolved"] == 1
    assert store.query_events("BTCUSDT")[-1]["gap_before"] is False
    assert store.verify_integrity()["valid"] is True




def test_historical_backfill_detects_gaps_even_when_newer_ids_are_already_stored(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    store.append_events([_event(100)])
    historical = store.append_events([_event(10), _event(12)])
    assert historical["id_gap_count"] == 2
    assert historical["id_gap_ranges"] == [[10, 12], [12, 100]]
    assert store.query_events("BTCUSDT", limit=10)[-1]["trade_id"] == 100
    assert store.verify_integrity()["valid"] is True

def test_source_file_manifest_is_immutable_and_idempotent(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    digest = "a" * 64
    recorded = store.record_source_file(
        "BTCUSDT", "BTCUSDT-aggTrades-2024-01.zip", digest, 2,
        first_trade_id=10, last_trade_id=12,
    )
    assert recorded["status"] == "recorded"
    duplicate = store.record_source_file(
        "BTCUSDT", "BTCUSDT-aggTrades-2024-01.zip", digest, 2,
        first_trade_id=10, last_trade_id=12,
    )
    assert duplicate["status"] == "duplicate"
    assert store.source_files("BTCUSDT")[0]["source_sha256"] == digest
    with pytest.raises(ValueError, match="冲突"):
        store.record_source_file(
            "BTCUSDT", "BTCUSDT-aggTrades-2024-01.zip", "b" * 64, 2,
            first_trade_id=10, last_trade_id=12,
        )
    with pytest.raises(ValueError, match="安全文件名"):
        store.record_source_file(
            "BTCUSDT", "../unsafe.zip", digest, 0,
        )

def test_agg_trade_archive_refuses_to_write_when_disk_reserve_is_low(tmp_path, monkeypatch):
    import shutil

    store = AggTradeArchiveStore(
        tmp_path / "trades.sqlite3", min_free_bytes=1024,
    )
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr(
        "backend.market_data.agg_trade_archive.shutil.disk_usage",
        lambda path: type(usage)(usage.total, usage.used, 100),
    )
    with pytest.raises(OSError, match="磁盘空间不足"):
        store.append_events([_event(1)])
    assert store.latest_trade_id("BTCUSDT") is None

def test_agg_trade_archive_rejects_conflicts_and_out_of_order_batch(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    store.append_events([_event(10)])
    with pytest.raises(ValueError, match="冲突"):
        store.append_events([_event(10, price="101")])
    with pytest.raises(ValueError, match="倒退"):
        store.append_events([_event(12), _event(11)])


def test_stream_automatically_rest_backfills_gap_before_persisting_live_event(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    store.append_events([_event(10)])
    gaps = []

    class FakeApp:
        def __init__(self, url, **callbacks):
            self.callbacks = callbacks
            self.url = url

        def run_forever(self, **kwargs):
            self.callbacks["on_open"](self)
            self.callbacks["on_message"](self, json.dumps({"stream": "btcusdt@aggTrade", "data": _event(13)}))

        def close(self):
            pass

    def history_fetcher(symbol, **kwargs):
        assert symbol == "BTCUSDT"
        assert kwargs["from_id"] == 11
        return {
            "status": "success",
            "events": [
                {
                    "symbol": "BTCUSDT", "trade_id": 11,
                    "timestamp_ms": 1_700_000_000_011,
                    "price": "100", "quantity": "0.1",
                    "buyer_is_maker": False,
                },
                {
                    "symbol": "BTCUSDT", "trade_id": 12,
                    "timestamp_ms": 1_700_000_000_012,
                    "price": "100", "quantity": "0.1",
                    "buyer_is_maker": False,
                },
            ],
        }

    stream = BinanceAggTradeArchiveStream(
        ["BTCUSDT"], store=store, on_gap=gaps.append,
        websocket_app_factory=FakeApp, history_fetcher=history_fetcher,
    )
    result = stream.run_forever(max_connections=1)
    assert result["connections"] == 1
    assert store.latest_trade_id("BTCUSDT") == 13
    assert gaps == []
    assert store.verify_integrity()["valid"] is True


def test_stream_marks_unreconciled_gap_when_rest_history_unavailable(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    store.append_events([_event(10)])
    gaps = []

    class FakeApp:
        def __init__(self, url, **callbacks):
            self.callbacks = callbacks

        def run_forever(self, **kwargs):
            self.callbacks["on_message"](self, json.dumps({"data": _event(13)}))

        def close(self):
            pass

    stream = BinanceAggTradeArchiveStream(
        ["BTCUSDT"], store=store, on_gap=gaps.append,
        websocket_app_factory=FakeApp,
        history_fetcher=lambda *args, **kwargs: {"status": "empty", "events": []},
    )
    stream.run_forever(max_connections=1)
    assert len(gaps) == 1
    assert gaps[0]["previous_trade_id"] == 10
    assert gaps[0]["current_trade_id"] == 13
    assert store.query_events("BTCUSDT")[-1]["gap_before"] is True



def test_live_agg_trade_message_holds_activity_lease(tmp_path):
    from backend.market_data.archive_activity_guard import retention_guard

    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3")
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    original = store.latest_trade_id
    observed = []

    def guarded(symbol):
        try:
            with retention_guard(coordination_db):
                pass
        except RuntimeError as error:
            if "活动回测/研究任务" not in str(error):
                raise
            observed.append(True)
        return original(symbol)

    store.latest_trade_id = guarded

    class FakeApp:
        def __init__(self, url, **callbacks):
            self.callbacks = callbacks

        def run_forever(self, **kwargs):
            self.callbacks["on_message"](self, json.dumps({"data": _event(1)}))

        def close(self):
            pass

    stream = BinanceAggTradeArchiveStream(
        ["BTCUSDT"],
        store=store,
        websocket_app_factory=FakeApp,
        history_fetcher=lambda *_args, **_kwargs: {"status": "empty", "events": []},
        activity_lock_database=coordination_db,
    )
    result = stream.run_forever(max_connections=1)
    assert result["connections"] == 1
    assert original("BTCUSDT") == 1
    assert observed
    assert result["snapshot"]["errors"] == 0
