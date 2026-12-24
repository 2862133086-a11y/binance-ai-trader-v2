import json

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
        "get_historical_funding_settlement_events",
        lambda symbol, **kwargs: {
            "status": "success",
            "data": [sample_event(kwargs["end_time_ms"])],
        },
    )

    result = cli.main([
        "--symbol", "btcusdt",
        "--start-time-ms", "1000",
        "--end-time-ms", "2000",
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
        "get_historical_funding_settlement_events",
        lambda *args, **kwargs: {"status": "error", "message": "offline"},
    )
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "1000",
        "--end-time-ms", "2000",
        "--database", str(tmp_path / "funding.sqlite3"),
    ])

    assert result == 1
    assert json.loads(capsys.readouterr().out)["message"] == "offline"


def test_history_cli_rejects_invalid_time_range_without_network(monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        raise AssertionError("network must not be called")

    monkeypatch.setattr(cli, "get_historical_funding_settlement_events", unexpected)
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

    monkeypatch.setattr(cli, "get_historical_funding_settlement_events", unexpected)
    result = cli.main([
        "--symbol", "BTCUSDT",
        "--start-time-ms", "2000",
        "--end-time-ms", "2000",
    ])
    assert result == 2
    assert "早于结束时间" in capsys.readouterr().err

