import json
from urllib.error import HTTPError

import pytest

from backend.market_data.binance_vision_archive_cli import main


def test_vision_cli_processes_months_in_order_and_reports_missing_files(capsys):
    calls = []

    def archive_func(market, symbol, interval, year, month, **kwargs):
        calls.append((year, month))
        if month == 2:
            raise HTTPError("url", 404, "missing", {}, None)
        return {"status": "success", "year": year, "month": month}

    result = main([
        "--market", "futures", "--symbol", "BTCUSDT", "--interval", "1h",
        "--start-month", "2024-01", "--end-month", "2024-03",
    ], archive_func=archive_func)
    payload = json.loads(capsys.readouterr().out)
    assert result == 0
    assert calls == [(2024, 1), (2024, 2), (2024, 3)]
    assert payload["months_archived_or_empty"] == 2
    assert payload["months_not_available"] == 1


def test_vision_cli_reports_download_errors(capsys):
    def archive_func(*args, **kwargs):
        raise RuntimeError("network unavailable")

    result = main([
        "--market", "spot", "--symbol", "BTCUSDT", "--interval", "1d",
        "--start-month", "2024-01", "--end-month", "2024-01",
    ], archive_func=archive_func)
    payload = json.loads(capsys.readouterr().out)
    assert result == 1
    assert payload["errors"] == 1
    assert payload["reports"][0]["reason"] == "network unavailable"


def test_vision_cli_rejects_ranges_over_120_months():
    with pytest.raises(SystemExit):
        main([
            "--market", "spot", "--symbol", "BTCUSDT", "--interval", "1d",
            "--start-month", "2010-01", "--end-month", "2025-01",
        ])
