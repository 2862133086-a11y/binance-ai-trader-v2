"""历史K线SQLite归档测试。"""

import json
import sqlite3
from datetime import datetime, timezone

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.kline_archive import KlineArchiveStore


def candles():
    return [
        {
            "open_time": 0,
            "close_time": 299_999,
            "open": 100, "high": 101, "low": 99,
            "close": 100, "volume": 10,
        },
        {
            "open_time": 300_000,
            "close_time": 599_999,
            "open": 100, "high": 102, "low": 99,
            "close": 101, "volume": 12,
        },
    ]


def test_archive_is_idempotent_and_queryable_by_market(tmp_path):
    store = KlineArchiveStore(tmp_path / "market.sqlite3")
    first = store.append_klines(
        "spot", "BTCUSDT", "5m", candles(), archived_at=1_000_000,
    )
    second = store.append_klines(
        "spot", "BTCUSDT", "5m", candles(), archived_at=1_000_001,
    )
    assert first["inserted"] == 2
    assert second["inserted"] == 0
    assert second["duplicates"] == 2
    assert store.query_klines("spot", "BTCUSDT", "5m") == candles()
    assert store.query_klines("futures", "BTCUSDT", "5m") == []
    assert store.verify_integrity()["valid"] is True


def test_archive_rejects_conflicting_history_without_partial_insert(tmp_path):
    store = KlineArchiveStore(tmp_path / "market.sqlite3")
    original = candles()
    store.append_klines(
        "futures", "BTCUSDT", "5m", original[:1], archived_at=1_000_000,
    )
    changed = [dict(original[0]), dict(original[1])]
    changed[0]["close"] = 100.5
    with pytest.raises(ValueError, match="内容冲突"):
        store.append_klines(
            "futures", "BTCUSDT", "5m", changed, archived_at=1_000_000,
        )
    assert len(store.query_klines("futures", "BTCUSDT", "5m")) == 1


def test_archive_detects_gaps_and_checksum_tampering(tmp_path):
    store = KlineArchiveStore(tmp_path / "market.sqlite3")
    rows = candles()
    store.append_klines(
        "spot", "ETHUSDT", "5m", rows, archived_at=1_000_000,
    )
    with sqlite3.connect(store.database_path) as db:
        db.execute(
            """UPDATE archived_klines SET payload_json=?
               WHERE market='spot' AND symbol='ETHUSDT' AND open_time=0""",
            ('{"close":999}',),
        )
        db.commit()
    result = store.verify_integrity()
    assert result["valid"] is False
    assert any(error.startswith("checksum:") for error in result["errors"])


def test_archive_rejects_invalid_market_symbol_and_gapped_batch(tmp_path):
    store = KlineArchiveStore(tmp_path / "market.sqlite3")
    with pytest.raises(ValueError, match="market"):
        store.append_klines("margin", "BTCUSDT", "5m", candles())
    with pytest.raises(ValueError, match="规范化"):
        store.append_klines("spot", "btcusdt", "5m", candles())
    gap = candles()
    gap[1]["open_time"] += 300_000
    gap[1]["close_time"] += 300_000
    with pytest.raises(ValueError, match="完整性检查"):
        store.append_klines("spot", "BTCUSDT", "5m", gap)


def test_archive_supports_natural_month_intervals(tmp_path):
    store = KlineArchiveStore(tmp_path / "monthly.sqlite3")
    rows = []
    for year, month, next_year, next_month in (
        (2020, 1, 2020, 2),
        (2020, 2, 2020, 3),
    ):
        opened = datetime(year, month, 1, tzinfo=timezone.utc)
        closed_next = datetime(next_year, next_month, 1, tzinfo=timezone.utc)
        rows.append({
            "open_time": int(opened.timestamp() * 1000),
            "close_time": int(closed_next.timestamp() * 1000) - 1,
            "open": 100, "high": 101, "low": 99,
            "close": 100, "volume": 10,
        })
    result = store.append_klines(
        "spot", "BTCUSDT", "1M", rows, archived_at=2_000_000_000,
    )
    assert result["inserted"] == 2
    assert store.find_gaps("spot", "BTCUSDT", "1M") == []


def test_kline_archive_cli_refuses_to_write_during_retention(tmp_path, monkeypatch, capsys):
    import backend.market_data.kline_archive_cli as cli

    coordination_db = tmp_path / "archive-activity.sqlite3"
    database = tmp_path / "market.sqlite3"

    class Provider:
        def fetch_klines_range(self, *args, **kwargs):
            return {
                "status": "success",
                "pages": 1,
                "data": [{
                    "open_time": 0, "close_time": 299_999,
                    "open": 100, "high": 101, "low": 99,
                    "close": 100, "volume": 10,
                }],
            }

    monkeypatch.setattr(cli, "BinanceSpotKlineProvider", Provider)
    with retention_guard(coordination_db):
        result = cli.main([
            "--market", "spot",
            "--symbol", "BTCUSDT",
            "--interval", "5m",
            "--start-time-ms", "0",
            "--end-time-ms", "299999",
            "--database", str(database),
            "--activity-lock-database", str(coordination_db),
        ])
    output = json.loads(capsys.readouterr().out)
    assert result == 2
    assert output["status"] == "blocked"
    assert "历史数据正在清理" in output["reason"]
    if database.exists():
        from backend.market_data.kline_archive import KlineArchiveStore
        store = KlineArchiveStore(database)
        assert store.query_klines(
            "spot", "BTCUSDT", "5m",
            start_time_ms=0, end_time_ms=299_999,
        ) == []



def test_find_gaps_can_be_scoped_to_recent_validation_window(tmp_path):
    store = KlineArchiveStore(tmp_path / "market.sqlite3")
    rows = candles()
    later = [dict(rows[1]), dict(rows[1])]
    later[0]["open_time"] = 900_000
    later[0]["close_time"] = 1_199_999
    later[1]["open_time"] = 1_200_000
    later[1]["close_time"] = 1_499_999
    store.append_klines(
        "spot", "BTCUSDT", "5m", rows,
        archived_at=1_000_000,
    )
    store.append_klines(
        "spot", "BTCUSDT", "5m", later,
        archived_at=1_000_001,
    )
    assert store.find_gaps(
        "spot", "BTCUSDT", "5m",
        start_time_ms=900_000, end_time_ms=1_499_999,
    ) == []
    assert store.find_gaps(
        "spot", "BTCUSDT", "5m",
        start_time_ms=300_000, end_time_ms=900_000,
    ) == [600_000]
