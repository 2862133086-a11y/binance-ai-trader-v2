import json

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data import funding_arbitrage_history_cli as cli
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)


def sample_event(timestamp):
    return {
        "timestamp_ms": timestamp,
        "funding_rate": 0.0001,
        "mark_price": 100_010.0,
        "spot_price": 100_005.0,
        "spot_price_timestamp_ms": timestamp - 1,
        "spot_price_source": "previous_closed_1m",
    }


def test_history_cli_downloads_and_persists_events(tmp_path, monkeypatch, capsys):
    database = tmp_path / "funding.sqlite3"
    monkeypatch.setattr(
        cli,
        "get_historical_funding_settlement_events_paginated",
        lambda symbol, **kwargs: {
            "status": "success",
            "data": [sample_event(kwargs["end_time_ms"])],
        },
    )

    result = cli.main([
        "--symbol", "btcusdt",
        "--start-time-ms", "1000",
        "--end-time-ms", "2000",
        "--max-events", "50",
        "--database", str(database),
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "success"
    assert output["inserted_events"] == 1
    with FundingArbitrageHistoryStore(str(database)) as store:
        assert len(store.load_settlement_events(
            "BTCUSDT", start_time_ms=1000, end_time_ms=2000
        )) == 1


def test_history_cli_reports_download_failure(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_historical_funding_settlement_events_paginated",
        lambda *args, **kwargs: {"status": "error", "message": "offline"},
    )
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "1000",
        "--end-time-ms", "2000",
        "--max-events", "50",
        "--database", str(tmp_path / "funding.sqlite3"),
    ])

    assert result == 1
    assert json.loads(capsys.readouterr().out)["message"] == "offline"


def test_history_cli_rejects_invalid_time_range_without_network(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(cli, "get_historical_funding_settlement_events_paginated", unexpected)
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "2000",
        "--end-time-ms", "1000",
    ])

    assert result == 2
    assert "时间范围无效" in capsys.readouterr().err

def test_history_cli_rejects_empty_time_range(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(cli, "get_historical_funding_settlement_events_paginated", unexpected)
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "2000",
        "--end-time-ms", "2000",
    ])
    assert result == 2
    assert "早于结束时间" in capsys.readouterr().err

def test_history_cli_persists_partial_paginated_result_and_next_cursor(tmp_path, monkeypatch, capsys):
    database = tmp_path / "funding.sqlite3"
    monkeypatch.setattr(
        cli,
        "get_historical_funding_settlement_events_paginated",
        lambda symbol, **kwargs: {
            "status": "partial",
            "data": [sample_event(2_000)],
            "has_more": True,
            "next_start_time_ms": 2_001,
            "warning": "limit reached",
        },
    )
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "1000",
        "--end-time-ms", "3000",
        "--max-events", "50",
        "--database", str(database),
    ])

    assert result == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "partial"
    assert output["has_more"] is True
    assert output["next_start_time_ms"] == 2_001


def test_history_cli_rejects_max_events_outside_bounds_without_network(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(cli, "get_historical_funding_settlement_events_paginated", unexpected)
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "1000",
        "--end-time-ms", "3000",
        "--max-events", "49",
    ])
    assert result == 2
    assert "50至200" in capsys.readouterr().err

def test_history_cli_treats_empty_continuation_page_as_complete(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "get_historical_funding_settlement_events_paginated",
        lambda symbol, **kwargs: {
            "status": "success",
            "data": [],
            "has_more": False,
            "next_start_time_ms": None,
        },
    )
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "1000",
        "--end-time-ms", "2000",
        "--database", str(tmp_path / "funding.sqlite3"),
    ])
    output = json.loads(capsys.readouterr().out)
    assert result == 0
    assert output["status"] == "success"
    assert output["downloaded_events"] == 0
    assert output["inserted_events"] == 0



def test_history_cli_refuses_to_write_during_retention(tmp_path, monkeypatch, capsys):
    coordination_db = tmp_path / "archive-activity.sqlite3"
    database = tmp_path / "funding.sqlite3"
    monkeypatch.setattr(
        cli,
        "get_historical_funding_settlement_events_paginated",
        lambda symbol, **kwargs: {
            "status": "success",
            "data": [sample_event(kwargs["end_time_ms"])],
        },
    )
    with retention_guard(coordination_db):
        result = cli.main([
            "--symbol", "BTCUSDT",
            "--start-time-ms", "1000",
            "--end-time-ms", "2000",
            "--database", str(database),
            "--activity-lock-database", str(coordination_db),
        ])
    output = json.loads(capsys.readouterr().out)
    assert result == 2
    assert output["status"] == "blocked"
    assert "历史数据正在清理" in output["message"]
    with FundingArbitrageHistoryStore(str(database)) as store:
        assert store.load_settlement_events(
            "BTCUSDT", start_time_ms=1000, end_time_ms=2000,
        ) == []
