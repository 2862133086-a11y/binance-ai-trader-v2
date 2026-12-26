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
    assert store.verify_integrity()["valid"] is True
    store.close()


def test_retention_systemd_timers_are_daily_and_services_are_network_isolated():
    from pathlib import Path

    market_service = Path("deploy/systemd/binance-market-data-retention.service").read_text()
    funding_service = Path("deploy/systemd/binance-funding-history-retention.service").read_text()
    market_timer = Path("deploy/systemd/binance-market-data-retention.timer").read_text()
    funding_timer = Path("deploy/systemd/binance-funding-history-retention.timer").read_text()
    borrow_timer = Path("deploy/systemd/binance-borrow-history-retention.timer").read_text()

    assert "User=binance-market-archive" in market_service
    assert "ReadWritePaths=/var/lib/binance-market-archive" in market_service
    assert "--only public-market" in market_service
    assert "--research-flow-database /var/lib/binance-market-archive/research_flow_archive.sqlite3" in market_service
    assert "User=binance-funding-archive" in funding_service
    assert "ReadWritePaths=/var/lib/binance-funding-archive" in funding_service
    assert "--only funding" in funding_service
    for service in (market_service, funding_service):
        assert "ProtectSystem=strict" in service
        assert "NoNewPrivileges=true" in service
        assert "RestrictAddressFamilies=AF_UNIX" in service
    for timer in (market_timer, funding_timer, borrow_timer):
        assert "OnCalendar=*-*-*" in timer
        assert "Persistent=true" in timer


def test_public_archive_and_funding_research_services_are_isolated_from_paper_account():
    from pathlib import Path

    market_units = (
        "deploy/systemd/binance-kline-archive.service",
        "deploy/systemd/binance-agg-trade-archive.service",
        "deploy/systemd/binance-market-data-retention.service",
    )
    for filename in market_units:
        content = Path(filename).read_text(encoding="utf-8")
        assert "User=binance-market-archive" in content
        assert "StateDirectory=binance-market-archive" in content
        assert "ReadWritePaths=/var/lib/binance-market-archive" in content
        assert "/var/lib/binance-ai-trader" not in content
        assert "paper-runtime.env" not in content

    research = Path("deploy/systemd/binance-funding-research.service").read_text()
    api = Path("deploy/systemd/binance-paper-api.service").read_text()
    assert "User=binance-funding-research" in research
    assert "EnvironmentFile=/etc/binance-ai-trader/funding-research.env" in research
    assert "StateDirectoryMode=2770" in research
    assert "UMask=0007" in research
    assert "FUNDING_RESEARCH_SHARED_GROUP_ACCESS=true" in research
    assert "ReadWritePaths=/var/lib/binance-funding-research" in research

    # The standalone Paper API deliberately does not depend on the optional
    # funding-research service or cross-service shared groups.
    assert "FUNDING_RESEARCH_SHARED_GROUP_ACCESS=false" in api
    assert "FUNDING_RESEARCH_SHARED_GROUP_ACCESS=true" not in api
    assert "SupplementaryGroups=" not in api
    assert "Wants=network-online.target binance-funding-research.service" not in api
    assert "After=network-online.target binance-funding-research.service" not in api
    assert "FUNDING_RESEARCH_DB_PATH=/var/lib/binance-ai-trader/funding_arbitrage_history.sqlite3" in api
    assert "PAPER_FUNDING_DATASET_DB_PATH=/var/lib/binance-ai-trader/funding_datasets.sqlite3" in api
    assert "PAPER_STRATEGY_REGISTRY_DB_PATH=/var/lib/binance-ai-trader/strategy_registry.sqlite3" in api
    assert "PAPER_STRATEGY_RESEARCH_QUEUE_DB_PATH=/var/lib/binance-ai-trader/strategy_research_queue.sqlite3" in api
    assert "PAPER_UNIFIED_PORTFOLIO_DB_PATH=/var/lib/binance-ai-trader/unified_portfolio.sqlite3" in api
    assert "PAPER_ALERT_AUDIT_DB_PATH=/var/lib/binance-ai-trader/alert_audit.sqlite3" in api
    assert "UnsetEnvironment=PAPER_STRATEGY_APPROVER_KEYS" in api

    archive_env = Path("deploy/data-archive.env.example").read_text()
    research_env = Path("deploy/funding-research.env.example").read_text()
    assert "FUNDING_RESEARCH_SHARED_GROUP_ACCESS=true" in research_env
    assert "RESEARCH_FLOW_ARCHIVE_DB_PATH=/var/lib/binance-market-archive/research_flow_archive.sqlite3" in archive_env
    for environment in (archive_env, research_env):
        assert "BINANCE_API_KEY" not in environment
        assert "BINANCE_API_SECRET" not in environment
        assert "PAPER_ADMIN_KEYS" not in environment


def test_borrow_retention_runs_without_network_access_and_uses_borrow_scope():
    from pathlib import Path

    service = Path("deploy/systemd/binance-borrow-history-retention.service").read_text()
    assert "User=binance-trader" in service
    assert "--only borrow" in service
    assert "RestrictAddressFamilies=AF_UNIX" in service
    assert "ReadWritePaths=/var/lib/binance-ai-trader" in service


def test_retention_cli_preflights_all_selected_databases_before_deleting(monkeypatch, capsys):
    from backend.market_data import archive_retention_cli

    events = []

    class FakeStore:
        def __init__(self, name):
            self.name = name

        def verify_integrity(self):
            events.append(("verify", self.name))
            return {"valid": True, "row_count": 1}

        def prune_before(self, cutoff, **kwargs):
            events.append(("prune", self.name))
            return {"deleted": 1, "cutoff_time_ms": cutoff}

    monkeypatch.setattr(
        archive_retention_cli, "KlineArchiveStore",
        lambda path: FakeStore("klines"),
    )
    monkeypatch.setattr(
        archive_retention_cli, "AggTradeArchiveStore",
        lambda path: FakeStore("agg_trades"),
    )
    monkeypatch.setattr(
        archive_retention_cli, "ResearchFlowArchiveStore",
        lambda path: FakeStore("research_flows"),
    )

    assert archive_retention_cli.main([
        "--only", "public-market", "--now-ms", "1700000000000",
    ]) == 0
    assert events == [
        ("verify", "klines"),
        ("verify", "agg_trades"),
        ("verify", "research_flows"),
        ("prune", "klines"),
        ("prune", "agg_trades"),
        ("prune", "research_flows"),
    ]
    assert '"status": "success"' in capsys.readouterr().out


def test_retention_cli_blocks_every_delete_if_any_database_integrity_fails(monkeypatch, capsys):
    from backend.market_data import archive_retention_cli

    events = []

    class FakeStore:
        def __init__(self, name, valid):
            self.name = name
            self.valid = valid

        def verify_integrity(self):
            events.append(("verify", self.name))
            return {"valid": self.valid, "row_count": 1}

        def prune_before(self, cutoff):
            events.append(("prune", self.name))
            return {"deleted": 1}

    monkeypatch.setattr(
        archive_retention_cli, "KlineArchiveStore",
        lambda path: FakeStore("klines", True),
    )
    monkeypatch.setattr(
        archive_retention_cli, "AggTradeArchiveStore",
        lambda path: FakeStore("agg_trades", False),
    )
    monkeypatch.setattr(
        archive_retention_cli, "ResearchFlowArchiveStore",
        lambda path: FakeStore("research_flows", True),
    )

    assert archive_retention_cli.main([
        "--only", "public-market", "--now-ms", "1700000000000",
    ]) == 2
    assert events == [("verify", "klines"), ("verify", "agg_trades")]
    output = capsys.readouterr().out
    assert '"status": "blocked"' in output
    assert "已阻止全部清理" in output


def test_funding_integrity_preflight_rejects_invalid_opportunity_json(tmp_path):
    store = FundingArbitrageHistoryStore(str(tmp_path / "funding-corrupt.sqlite3"))
    try:
        store._connection.execute(
            "INSERT INTO funding_opportunity_snapshots VALUES (?, ?, ?, ?)",
            ("BTCUSDT", 100, 200, "{invalid-json"),
        )
        result = store.verify_integrity()
        assert result["valid"] is False
        assert result["checked"]["opportunities"] == 1
        assert any(item.startswith("invalid_opportunity:") for item in result["errors"])
    finally:
        store.close()


def test_funding_only_retention_cli_runs_integrity_preflight(tmp_path, capsys):
    from backend.market_data.archive_retention_cli import main

    database = tmp_path / "funding.sqlite3"
    assert main([
        "--only", "funding",
        "--funding-database", str(database),
        "--now-ms", "1700000000000",
    ]) == 0
    output = capsys.readouterr().out
    assert '"funding_history"' in output
    assert '"integrity_preflight"' in output
    assert '"status": "success"' in output



def test_retention_cli_refuses_to_clean_when_cross_process_activity_is_registered(tmp_path, capsys):
    from backend.market_data.archive_activity_guard import activity_lease
    from backend.market_data.archive_retention_cli import main

    coordination_db = tmp_path / "shared-activity.sqlite3"
    with activity_lease(str(coordination_db), "active-backtest", ttl_seconds=30):
        result = main([
            "--only", "public-market",
            "--activity-lock-database", str(coordination_db),
            "--kline-database", str(tmp_path / "klines.sqlite3"),
            "--agg-trade-database", str(tmp_path / "trades.sqlite3"),
            "--now-ms", "1700000000000",
        ])
    assert result == 2
    output = capsys.readouterr().out
    assert '"status": "blocked"' in output
    assert "活动回测/研究任务" in output



def test_archive_activity_coordination_systemd_templates_share_database_and_group():
    from pathlib import Path

    services = [
        "binance-market-data-retention.service",
        "binance-funding-history-retention.service",
        "binance-borrow-history-retention.service",
        "binance-funding-research.service",
        "binance-paper-runtime.service",
        "binance-funding-history-archive.service",
        "binance-kline-archive.service",
        "binance-agg-trade-archive.service",
    ]
    expected = "Environment=ARCHIVE_ACTIVITY_LOCK_DATABASE=/var/lib/binance-archive-coordination/archive_activity.sqlite3"
    for name in services:
        content = Path("deploy/systemd", name).read_text(encoding="utf-8")
        assert expected in content
        group_lines = [line for line in content.splitlines() if line.startswith("SupplementaryGroups=")]
        assert any("binance-archive-coordination" in line.split("=", 1)[1].split() for line in group_lines)
        assert "/var/lib/binance-archive-coordination" in next(
            line for line in content.splitlines() if line.startswith("ReadWritePaths=")
        )

    # The standalone API only approves already-built immutable research
    # datasets; it does not build or archive them and therefore does not need
    # the archive coordination group or its writable database path.
    api = Path("deploy/systemd/binance-paper-api.service").read_text(encoding="utf-8")
    assert "ARCHIVE_ACTIVITY_LOCK_DATABASE=" not in api
    assert "SupplementaryGroups=" not in api
    assert "/var/lib/binance-archive-coordination" not in api

    setup = Path("deploy/setup_archive_coordination.sh").read_text(encoding="utf-8")
    assert "binance-market-archive" in setup
    assert "binance-funding-archive" in setup
    assert "binance-trader" in setup
    assert "binance-funding-research" in setup



def test_public_market_retention_cli_prunes_research_flows_under_one_guard(tmp_path):
    from backend.market_data.archive_retention_cli import main
    now = 1_800_000_000_200
    result = main([
        "--only", "public-market", "--now-ms", str(now),
        "--kline-database", str(tmp_path / "klines.sqlite3"),
        "--agg-trade-database", str(tmp_path / "trades.sqlite3"),
        "--research-flow-database", str(tmp_path / "flows.sqlite3"),
        "--activity-lock-database", str(tmp_path / "activity.sqlite3"),
    ])
    assert result == 0
