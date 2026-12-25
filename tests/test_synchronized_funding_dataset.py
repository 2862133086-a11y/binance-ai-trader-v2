"""同步资金费率数据集构建、对齐和版本校验测试。"""

import sqlite3

import pytest

from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
    build_synchronized_funding_dataset,
)


BASE = 1_700_000_100_000
STEP = 300_000


def candles(base, count, price):
    rows = []
    for index in range(count):
        open_time = base + index * STEP
        value = price + index
        rows.append({
            "open_time": open_time,
            "close_time": open_time + STEP - 1,
            "open": value,
            "high": value + 1,
            "low": value - 1,
            "close": value + 0.5,
            "volume": 1000 + index,
        })
    return rows


def make_stores(tmp_path, *, futures_count=2, event_age_ms=1000):
    kline_store = KlineArchiveStore(str(tmp_path / "klines.sqlite3"))
    spot = candles(BASE, 2, 100.0)
    futures = candles(BASE, futures_count, 100.2)
    archived_at = (BASE + 2 * STEP + 1000) / 1000
    kline_store.append_klines(
        "spot", "BTCUSDT", "5m", spot, archived_at=archived_at,
    )
    kline_store.append_klines(
        "futures", "BTCUSDT", "5m", futures, archived_at=archived_at,
    )
    history = FundingArbitrageHistoryStore(str(tmp_path / "funding.sqlite3"))
    event_time = BASE + 150_000
    history.record_settlement_events("BTCUSDT", [{
        "timestamp_ms": event_time,
        "funding_rate": 0.001,
        "mark_price": 100.2,
        "spot_price": 100.0,
        "spot_price_timestamp_ms": event_time - event_age_ms,
        "spot_price_source": "binance_public_spot_ticker",
    }])
    return kline_store, history, event_time


def build(kline_store, history, event_time, **overrides):
    params = {
        "symbol": "BTCUSDT",
        "interval": "5m",
        "start_time_ms": BASE,
        "end_time_ms": BASE + 2 * STEP - 1,
        "borrow_rate_snapshots": [{
            "symbol": "BTCUSDT",
            "timestamp_ms": BASE + 1000,
            "rate_per_hour": 0.0001,
            "available": True,
            "available_notional_usdt": 500.0,
            "source": "historical_borrow_rate",
        }],
    }
    params.update(overrides)
    return build_synchronized_funding_dataset(
        kline_store, history, **params,
    )


def test_builds_exactly_aligned_dataset_with_basis_funding_and_borrow_rates(tmp_path):
    klines, history, event_time = make_stores(tmp_path)
    dataset = build(klines, history, event_time)

    assert dataset["status"] == "success"
    assert dataset["quality"]["exactly_aligned"] is True
    assert dataset["quality"]["missing_candles_filled"] == 0
    assert dataset["metadata"]["candle_count"] == 2
    assert dataset["metadata"]["funding_event_count"] == 1
    assert dataset["metadata"]["borrow_rate_coverage_percent"] == 100
    assert dataset["candles"][0]["funding_events"][0]["timestamp_ms"] == event_time
    assert dataset["candles"][0]["funding_events"][0]["borrow_rate_per_hour"] == 0.0001
    assert dataset["candles"][0]["basis"]["close_rate"] > 0
    assert dataset["candles"][0]["borrow_rate_source"] == "historical_borrow_rate"
    assert dataset["candles"][0]["borrow_available"] is True
    assert dataset["candles"][0]["borrow_available_notional_usdt"] == 500.0
    assert dataset["candles"][0]["funding_events"][0]["borrow_available"] is True


def test_rejects_missing_perpetual_candles_without_forward_fill(tmp_path):
    klines, history, event_time = make_stores(tmp_path, futures_count=1)

    with pytest.raises(ValueError, match="数量不一致"):
        build(klines, history, event_time)


def test_rejects_stale_spot_price_attached_to_funding_event(tmp_path):
    klines, history, event_time = make_stores(tmp_path, event_age_ms=10_000)

    with pytest.raises(ValueError, match="价格质量不合格"):
        build(klines, history, event_time, max_spot_price_age_ms=5_000)


def test_rejects_borrow_snapshots_after_dataset_end(tmp_path):
    klines, history, event_time = make_stores(tmp_path)

    with pytest.raises(ValueError, match="结束时间之后"):
        build(
            klines, history, event_time,
            borrow_rate_snapshots=[{
                "symbol": "BTCUSDT",
                "timestamp_ms": BASE + 2 * STEP,
                "rate_per_hour": 0.0001,
                "source": "borrow_api",
            }],
        )


def test_immutable_dataset_store_is_idempotent_and_verifies_hash(tmp_path):
    klines, history, event_time = make_stores(tmp_path)
    dataset = build(klines, history, event_time)
    store = SynchronizedFundingDatasetStore(str(tmp_path / "datasets.sqlite3"))

    first = store.save(dataset, created_at=1_700_000_000)
    second = store.save(dataset, created_at=1_700_000_001)
    assert first["inserted"] is True
    assert second["inserted"] is False
    assert store.load(dataset["dataset_sha256"])["candles"] == dataset["candles"]
    assert store.list_versions("BTCUSDT", "5m")[0]["dataset_sha256"] == dataset["dataset_sha256"]

    with sqlite3.connect(store.database_path) as db:
        db.execute(
            "UPDATE synchronized_funding_datasets SET payload_json=? WHERE dataset_sha256=?",
            ('{"metadata":{},"candles":[]}', dataset["dataset_sha256"]),
        )
    with pytest.raises(ValueError, match="哈希校验"):
        store.load(dataset["dataset_sha256"])


def test_rejects_modified_dataset_before_saving(tmp_path):
    klines, history, event_time = make_stores(tmp_path)
    dataset = build(klines, history, event_time)
    dataset["candles"][0]["spot"]["close"] += 1
    store = SynchronizedFundingDatasetStore(str(tmp_path / "datasets.sqlite3"))

    with pytest.raises(ValueError, match="SHA-256"):
        store.save(dataset)


def test_borrow_rate_history_store_output_can_feed_dataset_builder(tmp_path):
    from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore

    klines, history, event_time = make_stores(tmp_path)
    borrow_store = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    borrow_store.record_snapshots("BTCUSDT", [{
        "timestamp_ms": BASE + 1000,
        "rate_per_hour": 0.0002,
        "available": True,
        "available_notional_usdt": 250.0,
        "source": "public_borrow_archive",
    }])
    snapshots = borrow_store.load_snapshots(
        "BTCUSDT",
        start_time_ms=BASE,
        end_time_ms=BASE + 2 * STEP - 1,
    )
    dataset = build(
        klines, history, event_time,
        borrow_rate_snapshots=snapshots,
    )

    assert dataset["candles"][0]["borrow_rate_per_hour"] == 0.0002
    assert dataset["candles"][0]["borrow_available"] is True
    assert dataset["candles"][0]["borrow_available_notional_usdt"] == 250.0


def test_unknown_borrow_availability_is_not_assumed_available(tmp_path):
    klines, history, event_time = make_stores(tmp_path)
    dataset = build(
        klines, history, event_time,
        borrow_rate_snapshots=[{
            "symbol": "BTCUSDT",
            "timestamp_ms": BASE + 1000,
            "rate_per_hour": 0.0001,
            "source": "rate_only_source",
        }],
    )

    assert dataset["candles"][0]["borrow_rate_per_hour"] == 0.0001
    assert dataset["candles"][0]["borrow_available"] is None
    assert dataset["candles"][0]["borrow_available_notional_usdt"] is None



def test_dataset_builder_holds_activity_lease_during_archive_reads(tmp_path):
    klines, history, event_time = make_stores(tmp_path)
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    original_query = klines.query_klines
    checked = []

    def guarded_query(*args, **kwargs):
        with pytest.raises(RuntimeError, match="活动回测/研究任务"):
            with __import__(
                "backend.market_data.archive_activity_guard",
                fromlist=["retention_guard"],
            ).retention_guard(coordination_db):
                pass
        checked.append(True)
        return original_query(*args, **kwargs)

    klines.query_klines = guarded_query
    dataset = build(
        klines,
        history,
        event_time,
        activity_lock_database=coordination_db,
    )
    assert dataset["status"] == "success"
    assert len(checked) == 2
