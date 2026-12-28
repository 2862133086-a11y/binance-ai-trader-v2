import json
import threading

import pytest

import backend.strategy.altcoin_monitor as altcoin_monitor
from backend.strategy.altcoin_monitor import run_monitor
from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner


def make_scanner(result=None):
    scanner = AltcoinAnomalyScanner(
        ticker_source=lambda: {
            "status": "success",
            "data": [],
        }
    )
    if result is None:
        result = {
            "status": "success",
            "scanned": 0,
            "alerts": [],
            "short_executable": False,
        }
    scanner.scan_market = lambda **kwargs: result
    return scanner


def test_monitor_runs_multiple_scans_and_persists_jsonl(tmp_path):
    output = tmp_path / "data" / "alerts.jsonl"
    calls = []
    scanner = make_scanner()

    def fake_scan(**kwargs):
        calls.append(kwargs)
        return {
            "status": "success",
            "scanned": 1,
            "alerts": [],
            "short_executable": False,
        }

    scanner.scan_market = fake_scan

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=2,
        output_path=output,
        wait_fn=lambda seconds: False,
    )

    records = [
        json.loads(line)
        for line in output.read_text(encoding="utf-8").splitlines()
    ]

    assert result["status"] == "stopped"
    assert result["iterations"] == 2
    assert result["trading_enabled"] is False
    assert len(calls) == 2
    assert len(records) == 2
    assert records[0]["iteration"] == 1
    assert records[1]["iteration"] == 2


def test_monitor_respects_pre_set_stop_event(tmp_path):
    stop_event = threading.Event()
    stop_event.set()
    scanner = make_scanner()

    result = run_monitor(
        scanner=scanner,
        stop_event=stop_event,
        output_path=tmp_path / "alerts.jsonl",
    )

    assert result["iterations"] == 0
    assert result["last_result"] is None
    assert not (tmp_path / "alerts.jsonl").exists()


def test_monitor_records_scanner_exceptions_and_continues(tmp_path):
    scanner = make_scanner()

    def broken_scan(**kwargs):
        raise RuntimeError("market endpoint failed")

    scanner.scan_market = broken_scan

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=2,
        output_path=tmp_path / "alerts.jsonl",
        wait_fn=lambda seconds: False,
    )

    records = [
        json.loads(line)
        for line in (tmp_path / "alerts.jsonl").read_text(
            encoding="utf-8"
        ).splitlines()
    ]
    assert result["iterations"] == 2
    assert all(
        item["result"]["status"] == "error"
        for item in records
    )


def test_monitor_can_run_without_persistence():
    scanner = make_scanner()

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=1,
        output_path=None,
    )

    assert result["iterations"] == 1
    assert result["output_path"] is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"interval_seconds": 59},
        {"interval_seconds": float("nan")},
        {"max_symbols": 0},
        {"max_symbols": 51},
        {"min_quote_volume": -1},
        {"max_iterations": 0},
        {"max_log_bytes": 100},
        {"backup_count": 0},
    ],
)
def test_monitor_rejects_invalid_configuration(kwargs):
    config = {"max_iterations": 1}
    config.update(kwargs)
    with pytest.raises(ValueError):
        run_monitor(
            scanner=make_scanner(),
            **config,
        )


def test_monitor_stops_if_persisting_report_fails(tmp_path):
    output_directory = tmp_path / "existing_directory"
    output_directory.mkdir()

    with pytest.raises(RuntimeError, match="持久化失败"):
        run_monitor(
            scanner=make_scanner(),
            interval_seconds=60,
            max_iterations=1,
            output_path=output_directory,
        )


def test_monitor_stops_if_report_contains_non_finite_values(tmp_path):
    scanner = make_scanner({
        "status": "success",
        "score": float("nan"),
    })

    with pytest.raises(RuntimeError, match="持久化失败"):
        run_monitor(
            scanner=scanner,
            interval_seconds=60,
            max_iterations=1,
            output_path=tmp_path / "alerts.jsonl",
        )



def test_monitor_reports_progress_after_each_scan():
    scanner = make_scanner()
    progress = []

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=2,
        output_path=None,
        wait_fn=lambda seconds: False,
        progress_fn=progress.append,
    )

    assert result["iterations"] == 2
    assert len(progress) == 2
    assert progress[0]["iteration"] == 1
    assert progress[1]["iteration"] == 2



def test_monitor_rotates_jsonl_logs_to_bounded_backups(tmp_path):
    output = tmp_path / "alerts.jsonl"

    result = run_monitor(
        scanner=make_scanner(),
        interval_seconds=60,
        max_iterations=20,
        output_path=output,
        max_log_bytes=1024,
        backup_count=2,
        wait_fn=lambda seconds: False,
    )

    assert result["iterations"] == 20
    assert output.exists()
    assert (tmp_path / "alerts.jsonl.1").exists()
    assert (tmp_path / "alerts.jsonl.2").exists()
    assert output.stat().st_size <= 1024


def test_monitor_rejects_single_report_larger_than_log_limit(tmp_path):
    scanner = make_scanner({
        "status": "success",
        "payload": "x" * 2000,
    })

    with pytest.raises(RuntimeError, match="单条扫描报告"):
        run_monitor(
            scanner=scanner,
            interval_seconds=60,
            max_iterations=1,
            output_path=tmp_path / "alerts.jsonl",
            max_log_bytes=1024,
        )



def test_default_monitor_fails_closed_when_contract_metadata_is_unavailable(
    monkeypatch,
):
    monkeypatch.setattr(
        altcoin_monitor,
        "get_futures_contract_metadata",
        lambda: {
            "status": "error",
            "message": "exchangeInfo unavailable",
            "data": [],
        },
    )

    result = run_monitor(
        interval_seconds=60,
        max_iterations=1,
        output_path=None,
    )

    assert result["iterations"] == 1
    assert result["last_result"]["status"] == "error"
    assert "exchangeInfo unavailable" in result["last_result"]["reason"]
    assert result["trading_enabled"] is False


def test_default_monitor_creates_private_order_book_history_database(
    monkeypatch, tmp_path,
):
    monkeypatch.setattr(
        altcoin_monitor,
        "get_futures_contract_metadata",
        lambda: {
            "status": "error",
            "message": "exchangeInfo unavailable",
            "data": [],
        },
    )
    output = tmp_path / "state" / "alerts.jsonl"
    result = run_monitor(
        interval_seconds=60,
        max_iterations=1,
        output_path=output,
    )
    database = tmp_path / "state" / "order_book_history.sqlite3"

    assert result["iterations"] == 1
    assert database.exists()
    assert database.stat().st_mode & 0o777 == 0o600
