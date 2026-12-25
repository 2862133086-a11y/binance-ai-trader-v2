import json

from backend.market_data.research_flow_archive_cli import main
from backend.market_data.research_flow_sources import normalize_liquidation_event


def test_research_flow_archive_cli_imports_only_normalized_jsonl(tmp_path, capsys):
    source = normalize_liquidation_event(
        {"o": {"s": "BTCUSDT", "S": "SELL", "z": "0.5",
               "ap": "50000", "T": 1_800_000_000_000}},
        source_url="https://fstream.binance.com/ws/!forceOrder@arr",
        observed_at_ms=1_800_000_000_100,
    )
    input_path = tmp_path / "records.jsonl"
    input_path.write_text(json.dumps(source) + "\n" + json.dumps(source) + "\n", encoding="utf-8")
    result = main([
        "--input-jsonl", str(input_path),
        "--database", str(tmp_path / "archive.sqlite3"),
        "--activity-lock-database", str(tmp_path / "activity.sqlite3"),
    ])
    report = json.loads(capsys.readouterr().out)
    assert result == 0
    assert report["inserted"] == 1
    assert report["duplicates"] == 1
    assert report["network_access"] is False
    assert report["trading_authorized"] is False


def test_research_flow_archive_cli_rejects_raw_untrusted_records(tmp_path, capsys):
    input_path = tmp_path / "raw.jsonl"
    input_path.write_text(json.dumps({"record_type": "onchain_transfer"}) + "\n", encoding="utf-8")
    result = main([
        "--input-jsonl", str(input_path),
        "--database", str(tmp_path / "archive.sqlite3"),
        "--activity-lock-database", str(tmp_path / "activity.sqlite3"),
    ])
    report = json.loads(capsys.readouterr().out)
    assert result == 1
    assert report["rejected"] == 1
