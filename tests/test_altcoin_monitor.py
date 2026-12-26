import json
import threading

import pytest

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


def test_monitor_writes_allowlisted_public_snapshot_atomically(tmp_path):
    from backend.strategy.altcoin_monitor import _public_snapshot

    public_file = tmp_path / "public" / "research.json"
    scanner = make_scanner({
        "status": "success",
        "scanned": 1,
        "error_count": 0,
        "candidate_count": 4,
        "alerts": [],
        "results": [{
            "status": "success",
            "symbol": "ZECUSDT",
            "stage": "normal",
            "anomaly_score": 4.5,
            "alert": False,
            "short_executable": True,
            "private_field": "must-not-leak",
            "market_context": {
                "quote_volume": 12345.0,
                "price_change_percent": 1.2,
                "last_price": 80.5,
                "contract_status": "TRADING",
            },
            "leverage_context": {"funding_rate": 0.01},
        }],
    })

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=1,
        output_path=None,
        public_snapshot_path=public_file,
    )
    snapshot = json.loads(public_file.read_text(encoding="utf-8"))

    assert result["trading_enabled"] is False
    assert snapshot["research_only"] is True
    assert snapshot["trading_enabled"] is False
    assert snapshot["results"][0] == {
        "symbol": "ZECUSDT",
        "status": "success",
        "stage": "normal",
        "anomaly_score": 4.5,
        "alert": False,
        "quote_volume": 12345.0,
        "price_change_percent": 1.2,
        "last_price": 80.5,
    }
    assert "private_field" not in public_file.read_text(encoding="utf-8")
    assert "leverage_context" not in public_file.read_text(encoding="utf-8")
    assert "contract_status" not in public_file.read_text(encoding="utf-8")
    assert not list(public_file.parent.glob("*.tmp"))


def test_public_snapshot_rejects_invalid_symbols_and_non_finite_numbers():
    from backend.strategy.altcoin_monitor import _public_snapshot

    snapshot = _public_snapshot({
        "scanned_at": "2026-12-27T00:00:00+00:00",
        "iteration": 1,
        "result": {
            "status": "success",
            "results": [
                {"status": "success", "symbol": "../secret", "alert": True},
                {"status": "success", "symbol": "BTCUSDT", "anomaly_score": float("nan"), "alert": True},
            ],
        },
    })

    assert len(snapshot["results"]) == 1
    assert snapshot["results"][0]["symbol"] == "BTCUSDT"
    assert snapshot["results"][0]["anomaly_score"] is None
    assert snapshot["results"][0]["alert"] is True


def test_monitor_stops_if_public_snapshot_write_fails(tmp_path):
    scanner = make_scanner()
    directory = tmp_path / "existing_directory"
    directory.mkdir()

    with pytest.raises(RuntimeError, match="公开研究快照写入失败"):
        run_monitor(
            scanner=scanner,
            interval_seconds=60,
            max_iterations=1,
            output_path=None,
            public_snapshot_path=directory,
        )
