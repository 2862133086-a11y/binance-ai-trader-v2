"""市场数据质量监控报告测试。"""

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore
from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.market_data_quality import build_market_data_quality_report
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
    build_synchronized_funding_dataset,
)


BASE = 1_700_000_100_000
STEP = 300_000
END = BASE + 2 * STEP - 1
NOW = BASE + 2 * STEP + 100_000


def make_data(tmp_path, *, futures_count=2, include_borrow=True, save_dataset=True):
    klines = KlineArchiveStore(str(tmp_path / "klines.sqlite3"))
    spot = []
    perpetual = []
    for index in range(2):
        open_time = BASE + index * STEP
        spot_price = 100.0 + index
        perp_price = 100.2 + index
        spot.append({
            "open_time": open_time, "close_time": open_time + STEP - 1,
            "open": spot_price, "high": spot_price + 1,
            "low": spot_price - 1, "close": spot_price + 0.5, "volume": 1000,
        })
    for index in range(futures_count):
        open_time = BASE + index * STEP
        perp_price = 100.2 + index
        perpetual.append({
            "open_time": open_time, "close_time": open_time + STEP - 1,
            "open": perp_price, "high": perp_price + 1,
            "low": perp_price - 1, "close": perp_price + 0.5, "volume": 1000,
        })
    archived_at = (BASE + 2 * STEP + 1000) / 1000
    klines.append_klines("spot", "BTCUSDT", "5m", spot, archived_at=archived_at)
    klines.append_klines("futures", "BTCUSDT", "5m", perpetual, archived_at=archived_at)

    funding = FundingArbitrageHistoryStore(str(tmp_path / "funding.sqlite3"))
    event_time = BASE + 150_000
    funding.record_settlement_events("BTCUSDT", [{
        "timestamp_ms": event_time,
        "funding_rate": 0.001,
        "mark_price": 100.2,
        "spot_price": 100.0,
        "spot_price_timestamp_ms": event_time - 1000,
        "spot_price_source": "public_spot_ticker",
    }])

    borrow = BorrowRateHistoryStore(str(tmp_path / "borrow.sqlite3"))
    borrow_snapshots = []
    if include_borrow:
        borrow.record_snapshots("BTCUSDT", [{
            "timestamp_ms": BASE + 1000,
            "rate_per_hour": 0.0001,
            "available": True,
            "available_notional_usdt": 500,
            "source": "public_borrow_archive",
        }])
        borrow_snapshots = borrow.load_snapshots(
            "BTCUSDT", start_time_ms=BASE, end_time_ms=END,
        )

    datasets = SynchronizedFundingDatasetStore(str(tmp_path / "datasets.sqlite3"))
    if save_dataset and futures_count == 2:
        dataset = build_synchronized_funding_dataset(
            klines, funding,
            symbol="BTCUSDT", interval="5m",
            start_time_ms=BASE, end_time_ms=END,
            borrow_rate_snapshots=borrow_snapshots,
        )
        datasets.save(dataset)
    return klines, funding, borrow, datasets


def report(stores, **overrides):
    klines, funding, borrow, datasets = stores
    params = {
        "symbol": "BTCUSDT",
        "interval": "5m",
        "start_time_ms": BASE,
        "end_time_ms": END,
        "now_ms": NOW,
    }
    params.update(overrides)
    return build_market_data_quality_report(
        klines, funding, borrow, datasets, **params,
    )


def test_quality_report_is_healthy_for_aligned_complete_sources(tmp_path):
    result = report(make_data(tmp_path))

    assert result["status"] == "healthy"
    assert result["summary"]["exactly_aligned"] is True
    assert result["summary"]["spot_candles"] == 2
    assert result["summary"]["perpetual_candles"] == 2
    assert result["summary"]["funding_event_count"] == 1
    assert result["summary"]["borrow_rate_snapshot_count"] == 1
    assert result["summary"]["latest_borrow_available"] is True
    assert result["summary"]["dataset_version_count"] == 1
    assert result["alerts"] == []
    assert result["automatic_repair"] is False
    assert result["missing_data_filled"] is False


def test_quality_report_warns_when_borrow_rates_and_dataset_versions_are_missing(tmp_path):
    result = report(make_data(
        tmp_path, include_borrow=False, save_dataset=False,
    ))

    assert result["status"] == "warning"
    codes = {item["code"] for item in result["alerts"]}
    assert "BORROW_RATE_HISTORY_MISSING" in codes
    assert "SYNCHRONIZED_DATASET_MISSING" in codes


def test_quality_report_errors_on_spot_perpetual_coverage_mismatch(tmp_path):
    result = report(make_data(tmp_path, futures_count=1, save_dataset=False))

    assert result["status"] == "error"
    assert result["summary"]["exactly_aligned"] is False
    assert "SPOT_FUTURES_MISALIGNED" in {
        item["code"] for item in result["alerts"]
    }


def test_quality_report_warns_on_stale_kline_and_borrow_sources(tmp_path):
    stores = make_data(tmp_path)
    result = report(
        stores,
        now_ms=BASE + 2 * STEP + 3_000_000,
        max_kline_age_ms=900_000,
        max_borrow_rate_age_ms=900_000,
    )

    codes = {item["code"] for item in result["alerts"]}
    assert result["status"] == "warning"
    assert "KLINE_DATA_STALE" in codes
    assert "BORROW_RATE_STALE" in codes


def test_quality_report_rejects_invalid_time_range(tmp_path):
    stores = make_data(tmp_path)
    with pytest.raises(ValueError, match="不能晚于"):
        report(stores, start_time_ms=END, end_time_ms=BASE)


def test_quality_report_detects_archive_payload_hash_tampering(tmp_path):
    import json
    import sqlite3

    stores = make_data(tmp_path)
    klines = stores[0]
    with sqlite3.connect(klines.database_path) as db:
        row = db.execute(
            """SELECT payload_json FROM archived_klines
               WHERE market='spot' AND symbol='BTCUSDT' ORDER BY open_time LIMIT 1"""
        ).fetchone()
        candle = json.loads(row[0])
        candle["close"] += 0.25
        db.execute(
            """UPDATE archived_klines SET payload_json=?
               WHERE market='spot' AND symbol='BTCUSDT' AND open_time=?""",
            (
                json.dumps(candle, sort_keys=True, separators=(",", ":")),
                candle["open_time"],
            ),
        )

    result = report(stores)
    assert result["status"] == "error"
    assert "KLINE_ARCHIVE_HASH_INVALID" in {
        item["code"] for item in result["alerts"]
    }


def test_quality_report_detects_uncovered_start_and_end_of_requested_range(tmp_path):
    stores = make_data(tmp_path)
    result = report(
        stores,
        start_time_ms=BASE - STEP,
        end_time_ms=END + STEP,
    )

    assert result["status"] == "error"
    codes = {item["code"] for item in result["alerts"]}
    assert "KLINE_RANGE_START_UNCOVERED" in codes
    assert "KLINE_RANGE_END_UNCOVERED" in codes


def test_quality_report_holds_activity_lease_during_archive_checks(tmp_path, monkeypatch):
    import backend.market_data.market_data_quality as quality_module

    stores = make_data(tmp_path)
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    monkeypatch.setattr(
        quality_module,
        "DEFAULT_ACTIVITY_LOCK_DATABASE",
        coordination_db,
    )
    original = stores[0].verify_integrity
    observed = []

    def guarded():
        try:
            with retention_guard(coordination_db):
                pass
        except RuntimeError as error:
            if "活动回测/研究任务" not in str(error):
                raise
            observed.append(True)
        return original()

    stores[0].verify_integrity = guarded
    result = build_market_data_quality_report(
        *stores,
        symbol="BTCUSDT",
        interval="5m",
        start_time_ms=BASE,
        end_time_ms=END,
        now_ms=NOW,
        activity_lock_database=coordination_db,
    )
    assert result["status"] == "healthy"
    assert observed == [True]
