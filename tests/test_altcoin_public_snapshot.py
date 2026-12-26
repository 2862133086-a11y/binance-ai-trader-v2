import json
import os
from datetime import datetime, timezone

import pytest

from backend.strategy.altcoin_monitor import run_monitor
from backend.strategy.altcoin_scanner import AltcoinAnomalyScanner
from backend.strategy.altcoin_public_snapshot import (
    build_public_snapshot,
    write_public_snapshot,
)


def sample_record():
    return {
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "iteration": 7,
        "result": {
            "status": "partial",
            "scanned": 2,
            "candidate_count": 25,
            "error_count": 1,
            "leverage_context_error_count": 1,
            "account_balance": 200,
            "api_key": "must-not-leak",
            "results": [
                {
                    "symbol": "ETHUSDT",
                    "status": "success",
                    "stage": "early_watch",
                    "anomaly_score": 12.5,
                    "alert": True,
                    "early_move_detected": True,
                    "pump_detected": False,
                    "exhaustion_signal": False,
                    "reversal_confirmed": False,
                    "market_context": {
                        "last_price": 2500.5,
                        "price_change_percent": 2.3,
                        "quote_volume": 100000000,
                        "contract_status": "TRADING",
                    },
                    "leverage_context": {
                        "funding_rate": 0.01,
                        "open_interest_change_percent": 99,
                    },
                    "warning": "private or untrusted free text",
                },
                {
                    "symbol": "../bad",
                    "status": "success",
                    "stage": "normal",
                    "alert": True,
                },
            ],
            "internal_traceback": "must-not-leak",
        },
    }


def test_public_snapshot_uses_strict_allowlist_and_safe_flags():
    snapshot = build_public_snapshot(sample_record())

    assert snapshot["schema_version"] == 1
    assert snapshot["status"] == "partial"
    assert snapshot["scanned"] == 2
    assert snapshot["alert_count"] == 1
    assert snapshot["research_only"] is True
    assert snapshot["trading_enabled"] is False
    assert len(snapshot["results"]) == 1
    item = snapshot["results"][0]
    assert item["symbol"] == "ETHUSDT"
    assert item["market"]["last_price"] == 2500.5
    encoded = json.dumps(snapshot, ensure_ascii=False)
    for forbidden in (
        "api_key",
        "must-not-leak",
        "account_balance",
        "funding_rate",
        "open_interest_change_percent",
        "internal_traceback",
        "contract_status",
        "warning",
    ):
        assert forbidden not in encoded


@pytest.mark.parametrize("symbol", ["USDT", "BTC", "btcusdt", "BTCUSDC", "../USDT"])
def test_public_snapshot_rejects_invalid_usdt_symbols(symbol):
    record = sample_record()
    record["result"]["results"][0]["symbol"] = symbol
    snapshot = build_public_snapshot(record)
    assert snapshot["results"] == []


def test_public_snapshot_rejects_invalid_timestamp():
    record = sample_record()
    record["scanned_at"] = "not-a-time"
    with pytest.raises(ValueError):
        build_public_snapshot(record)


def test_public_snapshot_sanitizes_non_finite_numbers():
    record = sample_record()
    record["result"]["results"][0]["anomaly_score"] = float("nan")
    snapshot = build_public_snapshot(record)
    assert snapshot["results"][0]["anomaly_score"] is None


def test_public_snapshot_is_atomic_json_with_public_read_mode(tmp_path):
    target = tmp_path / "research" / "snapshot.json"
    write_public_snapshot(sample_record(), target)

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["trading_enabled"] is False
    assert target.stat().st_mode & 0o777 == 0o644
    assert not list(target.parent.glob("*.tmp"))
    assert not list(target.parent.glob(".*.tmp"))


def test_monitor_writes_separate_public_snapshot(tmp_path):
    scanner = AltcoinAnomalyScanner(ticker_source=lambda: {"status": "success", "data": []})
    scanner.scan_market = lambda **kwargs: sample_record()["result"]
    private_log = tmp_path / "private.jsonl"
    public_file = tmp_path / "public" / "snapshot.json"

    result = run_monitor(
        scanner=scanner,
        interval_seconds=60,
        max_iterations=1,
        output_path=private_log,
        public_output_path=public_file,
    )

    private_record = json.loads(private_log.read_text(encoding="utf-8").splitlines()[0])
    public_record = json.loads(public_file.read_text(encoding="utf-8"))
    assert result["iterations"] == 1
    assert result["trading_enabled"] is False
    assert private_record["result"]["account_balance"] == 200
    assert "account_balance" not in json.dumps(public_record)


def test_monitor_rejects_same_private_and_public_path(tmp_path):
    target = tmp_path / "same.json"
    scanner = AltcoinAnomalyScanner(ticker_source=lambda: {"status": "success", "data": []})
    with pytest.raises(ValueError, match="必须使用不同文件"):
        run_monitor(
            scanner=scanner,
            output_path=target,
            public_output_path=target,
        )


@pytest.mark.parametrize("malformed", [[], {}, None])
def test_public_snapshot_handles_malformed_status_values(malformed):
    record = sample_record()
    record["result"]["status"] = malformed
    record["result"]["results"][0]["status"] = malformed
    snapshot = build_public_snapshot(record)
    assert snapshot["status"] == "error"
    assert snapshot["results"][0]["status"] == "error"
