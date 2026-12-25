"""滚动两年市场数据保留策略测试。"""
from datetime import datetime, timezone

import pytest

from backend.market_data.archive_retention import two_year_cutoff_ms
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.agg_trade_archive import AggTradeArchiveStore
from backend.market_data.borrow_rate_history_store import BorrowRateHistoryStore
from backend.market_data.funding_arbitrage_history_store import FundingArbitrageHistoryStore


def _candle(open_time):
    return {
        "open_time": open_time,
        "close_time": open_time + 299_999,
        "open": 100, "high": 101, "low": 99,
        "close": 100, "volume": 10,
    }


def _trade(trade_id, timestamp_ms):
    return {
        "e": "aggTrade", "E": timestamp_ms, "s": "BTCUSDT",
        "a": trade_id, "p": "100", "q": "0.1",
        "f": trade_id, "l": trade_id, "T": timestamp_ms,
        "m": False, "M": True,
    }


def test_two_year_cutoff_uses_utc_calendar_and_handles_leap_day():
    now = int(datetime(2024, 2, 29, tzinfo=timezone.utc).timestamp() * 1000)
    cutoff = datetime.fromtimestamp(two_year_cutoff_ms(now) / 1000, timezone.utc)
    assert (cutoff.year, cutoff.month, cutoff.day) == (2022, 2, 28)


@pytest.mark.parametrize("value", [True, 0, -1, 1.5, "123", 9_223_372_036_854_775_807])
def test_two_year_cutoff_rejects_invalid_timestamp(value):
    with pytest.raises(ValueError):
        two_year_cutoff_ms(value)


def test_kline_pruning_deletes_only_rows_before_cutoff(tmp_path):
    store = KlineArchiveStore(tmp_path / "klines.sqlite3")
    store.append_klines(
        "spot", "BTCUSDT", "5m",
        [_candle(0), _candle(300_000), _candle(600_000)],
        archived_at=2_000,
    )
    result = store.prune_before(300_000)
    assert result["deleted"] == 1
    assert [row["open_time"] for row in store.query_klines("spot", "BTCUSDT", "5m")] == [300_000, 600_000]
    assert store.verify_integrity()["valid"] is True


def test_agg_trade_pruning_keeps_manifest_and_resets_first_retained_gap(tmp_path):
    store = AggTradeArchiveStore(tmp_path / "trades.sqlite3", min_free_bytes=0)
    store.append_events([_trade(10, 100), _trade(11, 200)])
    store.append_events([_trade(14, 400)])
    store.record_source_file(
        "BTCUSDT", "BTCUSDT-aggTrades-2024-01.zip", "a" * 64,
        3, first_trade_id=10, last_trade_id=14,
    )
    result = store.prune_before(300)
    assert result["deleted"] == 2
    assert result["source_manifests_retained"] is True
    rows = store.query_events("BTCUSDT")
    assert len(rows) == 1 and rows[0]["trade_id"] == 14
    assert rows[0]["gap_before"] is False
    assert len(store.source_files("BTCUSDT")) == 1
    assert store.verify_integrity()["valid"] is True


def test_borrow_rate_pruning_keeps_recent_snapshots(tmp_path):
    store = BorrowRateHistoryStore(tmp_path / "borrow.sqlite3")
    snapshots = [
        {"timestamp_ms": 100, "rate_per_hour": 0.0001, "available": True,
         "available_notional_usdt": 100, "source": "test"},
        {"timestamp_ms": 200, "rate_per_hour": 0.0001, "available": True,
         "available_notional_usdt": 100, "source": "test"},
    ]
    store.record_snapshots("BTCUSDT", snapshots, recorded_at=1)
    assert store.prune_before(200)["deleted"] == 1
    assert len(store.load_snapshots(
        "BTCUSDT", start_time_ms=1, end_time_ms=300,
    )) == 1
    assert store.verify_integrity()["valid"] is True


def test_funding_history_pruning_covers_settlements_forecasts_and_opportunities(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "funding.sqlite3"))
    connection = store._connection
    connection.execute(
        "INSERT INTO funding_settlements VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("BTCUSDT", 100, 0.001, 100, 100, 99, "test"),
    )
    connection.execute(
        "INSERT INTO funding_settlements VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("BTCUSDT", 200, 0.001, 100, 100, 199, "test"),
    )
    connection.execute(
        "INSERT INTO funding_forecasts VALUES (?, ?, ?, ?, ?)",
        ("BTCUSDT", 100, 200, 0.001, "test"),
    )
    connection.execute(
        "INSERT INTO funding_forecasts VALUES (?, ?, ?, ?, ?)",
        ("BTCUSDT", 200, 300, 0.001, "test"),
    )
    connection.execute(
        "INSERT INTO funding_opportunity_snapshots VALUES (?, ?, ?, ?)",
        ("BTCUSDT", 100, 200, "{}"),
    )
    connection.execute(
        "INSERT INTO funding_opportunity_snapshots VALUES (?, ?, ?, ?)",
        ("BTCUSDT", 200, 300, "{}"),
    )
    result = store.prune_before(200)
    assert result == {
        "cutoff_time_ms": 200,
        "deleted_settlements": 1,
        "deleted_forecasts": 1,
        "deleted_opportunity_snapshots": 1,
    }
    assert connection.execute("SELECT COUNT(*) FROM funding_settlements").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM funding_forecasts").fetchone()[0] == 1
    assert connection.execute("SELECT COUNT(*) FROM funding_opportunity_snapshots").fetchone()[0] == 1
    store.close()


def test_retention_systemd_timers_are_daily_and_services_are_network_isolated():
    from pathlib import Path

    market_service = Path("deploy/systemd/binance-market-data-retention.service").read_text()
    funding_service = Path("deploy/systemd/binance-funding-history-retention.service").read_text()
    market_timer = Path("deploy/systemd/binance-market-data-retention.timer").read_text()
    funding_timer = Path("deploy/systemd/binance-funding-history-retention.timer").read_text()

    assert "User=binance-trader" in market_service
    assert "ReadWritePaths=/var/lib/binance-ai-trader" in market_service
    assert "--only market" in market_service
    assert "User=binance-funding-archive" in funding_service
    assert "ReadWritePaths=/var/lib/binance-funding-archive" in funding_service
    assert "--only funding" in funding_service
    for service in (market_service, funding_service):
        assert "ProtectSystem=strict" in service
        assert "NoNewPrivileges=true" in service
        assert "RestrictAddressFamilies=AF_UNIX" in service
    for timer in (market_timer, funding_timer):
        assert "OnCalendar=*-*-*" in timer
        assert "Persistent=true" in timer
