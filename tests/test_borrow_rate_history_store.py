"""历史借币利率与可借额度存储测试。"""

import sqlite3

import pytest

from backend.market_data.archive_activity_guard import retention_guard
from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore


def snapshot(timestamp, **overrides):
    item = {
        "timestamp_ms": timestamp,
        "rate_per_hour": 0.0001,
        "available": True,
        "available_notional_usdt": 500.0,
        "source": "public_borrow_rate_archive",
    }
    item.update(overrides)
    return item


def test_borrow_rate_store_is_idempotent_and_supports_as_of_queries(tmp_path):
    store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    snapshots = [
        snapshot(1_700_000_000_000),
        snapshot(
            1_700_000_060_000,
            rate_per_hour=0.0002,
            available=False,
            available_notional_usdt=None,
        ),
    ]

    first = store.record_snapshots("BTCUSDT", snapshots, recorded_at=1_700_000_000.0)
    second = store.record_snapshots("BTCUSDT", snapshots, recorded_at=1_700_000_001.0)

    assert first["inserted"] == 2
    assert second["inserted"] == 0
    assert second["duplicates"] == 2
    latest = store.latest_as_of(
        "BTCUSDT",
        as_of_timestamp_ms=1_700_000_060_500,
        max_age_ms=1000,
    )
    assert latest["rate_per_hour"] == 0.0002
    assert latest["available"] is False
    assert latest["age_ms"] == 500
    assert store.latest_as_of(
        "BTCUSDT",
        as_of_timestamp_ms=1_700_000_100_000,
        max_age_ms=1000,
    ) is None
    assert len(store.load_snapshots(
        "BTCUSDT",
        start_time_ms=1_700_000_000_000,
        end_time_ms=1_700_000_060_000,
    )) == 2


def test_conflicting_snapshot_rejects_entire_batch(tmp_path):
    store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    store.record_snapshots("BTCUSDT", [snapshot(1_700_000_060_000)])

    with pytest.raises(ValueError, match="内容冲突"):
        store.record_snapshots("BTCUSDT", [
            snapshot(1_700_000_000_000),
            snapshot(1_700_000_060_000, rate_per_hour=0.0003),
        ])

    assert store.coverage("BTCUSDT")[0]["snapshots"] == 1


@pytest.mark.parametrize(
    "items",
    [
        [snapshot(1_700_000_000_000), snapshot(1_700_000_000_000)],
        [snapshot(1_700_000_060_000), snapshot(1_700_000_000_000)],
        [snapshot(1_700_000_000_000, rate_per_hour=-0.1)],
        [snapshot(1_700_000_000_000, available=True, available_notional_usdt=0)],
        [snapshot(1_700_000_000_000, available=False, available_notional_usdt=10)],
        [snapshot(1_700_000_000_000, available=1)],
    ],
)
def test_rejects_invalid_borrow_rate_snapshots(tmp_path, items):
    store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    with pytest.raises(ValueError):
        store.record_snapshots("BTCUSDT", items)


def test_borrow_rate_store_integrity_detects_payload_tampering(tmp_path):
    store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    store.record_snapshots("BTCUSDT", [snapshot(1_700_000_000_000)])
    assert store.verify_integrity()["valid"] is True

    with sqlite3.connect(store.database_path) as db:
        db.execute(
            "UPDATE borrow_rate_snapshots SET rate_per_hour=? WHERE symbol=?",
            (0.001, "BTCUSDT"),
        )
    result = store.verify_integrity()
    assert result["valid"] is False
    assert result["errors"][0].startswith("checksum:BTCUSDT/")


def test_rejects_borrow_snapshot_for_another_symbol(tmp_path):
    store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    with pytest.raises(ValueError, match="交易对不匹配"):
        store.record_snapshots("BTCUSDT", [
            snapshot(1_700_000_000_000, symbol="ETHUSDT"),
        ])


def test_borrow_history_reads_and_writes_block_during_retention(tmp_path):
    lock_path = tmp_path / "activity.sqlite3"
    store = BorrowRateHistoryStore(
        str(tmp_path / "borrow.sqlite3"),
        activity_lock_database=str(lock_path),
    )
    store.record_snapshots("BTCUSDT", [snapshot(1_700_000_000_000)])

    with retention_guard(str(lock_path), task_id="test-retention"):
        operations = [
            lambda: store.record_snapshots(
                "BTCUSDT", [snapshot(1_700_000_060_000)]
            ),
            lambda: store.load_snapshots(
                "BTCUSDT",
                start_time_ms=1_700_000_000_000,
                end_time_ms=1_700_000_060_000,
            ),
            lambda: store.latest_as_of(
                "BTCUSDT",
                as_of_timestamp_ms=1_700_000_000_001,
                max_age_ms=1000,
            ),
            lambda: store.coverage("BTCUSDT"),
            lambda: store.verify_integrity(),
        ]
        for operation in operations:
            with pytest.raises(RuntimeError, match="正在清理"):
                operation()

        # Retention owns the exclusive guard and must be able to preflight
        # integrity without attempting to acquire a conflicting activity lease.
        assert store.verify_integrity(activity_guard=False)["valid"] is True
