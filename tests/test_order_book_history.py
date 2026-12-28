import os
import time

import pytest

from backend.market_data.order_book_history import (
    OrderBookHistoryStore,
    summarize_order_book,
)


def book(timestamp, bid_price=99.9, ask_price=100.1, bid_qty=100, ask_qty=100):
    return {
        "symbol": "DOGEUSDT",
        "timestamp": timestamp,
        "last_update_id": timestamp,
        "bids": [[str(bid_price), str(bid_qty)], ["99.8", "50"]],
        "asks": [[str(ask_price), str(ask_qty)], ["100.2", "50"]],
    }


def test_summarize_order_book_calculates_depth_spread_and_imbalance():
    result = summarize_order_book(book(1000))
    assert result["symbol"] == "DOGEUSDT"
    assert result["bid_depth_usdt"] > 0
    assert result["ask_depth_usdt"] > 0
    assert result["total_depth_usdt"] == (
        result["bid_depth_usdt"] + result["ask_depth_usdt"]
    )
    assert result["spread_bps"] > 0
    assert -1 <= result["book_imbalance"] <= 1


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"symbol": "DOGEUSDT", "timestamp": True, "last_update_id": 1,
         "bids": [["99", "1"]], "asks": [["101", "1"]]},
        {"symbol": "DOGEUSDT", "timestamp": 1, "last_update_id": 1,
         "bids": [["101", "1"]], "asks": [["100", "1"]]},
        {"symbol": "DOGEUSDT", "timestamp": 1, "last_update_id": 1,
         "bids": [["99", "0"]], "asks": [["101", "1"]]},
        {"symbol": "DOGEUSDT", "timestamp": 1, "last_update_id": 1,
         "bids": [["nan", "1"]], "asks": [["101", "1"]]},
    ],
)
def test_summarize_order_book_rejects_invalid_payload(payload):
    with pytest.raises(ValueError):
        summarize_order_book(payload)


def test_store_waits_for_minimum_baseline_and_then_calculates_changes(tmp_path):
    now = int(time.time() * 1000)
    store = OrderBookHistoryStore(
        tmp_path / "history.sqlite3",
        baseline_min_age_seconds=60,
        baseline_max_age_seconds=300,
        retention_seconds=600,
    )
    first = store.record(book(now), now_ms=now)
    assert first["status"] == "baseline_pending"

    second_time = now + 61000
    second = store.record(
        book(second_time, bid_qty=150, ask_qty=150, bid_price=99.8, ask_price=100.2),
        now_ms=second_time,
    )
    assert second["status"] == "success"
    assert second["metrics"]["order_book_depth_change_percent"] > 0
    assert second["metrics"]["spread_change_percent"] > 0
    assert second["liquidity_quality"] == "unrated"


def test_store_rejects_out_of_order_snapshot(tmp_path):
    now = int(time.time() * 1000)
    store = OrderBookHistoryStore(
        tmp_path / "history.sqlite3",
        baseline_min_age_seconds=60,
        baseline_max_age_seconds=300,
        retention_seconds=600,
    )
    store.record(book(now), now_ms=now)
    with pytest.raises(ValueError):
        store.record(book(now), now_ms=now)


def test_store_rejects_stale_snapshot(tmp_path):
    now = int(time.time() * 1000)
    store = OrderBookHistoryStore(
        tmp_path / "history.sqlite3",
        max_snapshot_age_seconds=30,
    )
    result = store.record(book(now - 60000), now_ms=now)
    assert result["status"] == "stale"


def test_database_file_is_private(tmp_path):
    now = int(time.time() * 1000)
    path = tmp_path / "history.sqlite3"
    store = OrderBookHistoryStore(
        path,
        baseline_min_age_seconds=60,
        baseline_max_age_seconds=300,
        retention_seconds=600,
    )
    store.record(book(now), now_ms=now)
    assert os.stat(path).st_mode & 0o777 == 0o600


def test_store_rejects_symlink_database(tmp_path):
    target = tmp_path / "target.sqlite3"
    link = tmp_path / "link.sqlite3"
    link.symlink_to(target)
    with pytest.raises(ValueError):
        OrderBookHistoryStore(link)
