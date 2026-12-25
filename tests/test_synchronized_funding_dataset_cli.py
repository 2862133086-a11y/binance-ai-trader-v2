"""同步资金费率数据集CLI测试。"""

import json

import pytest

from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.synchronized_funding_dataset_cli import (
    _load_borrow_rates,
    main,
)


BASE = 1_700_000_100_000
STEP = 300_000


def add_history(kline_db, funding_db):
    archive = KlineArchiveStore(str(kline_db))
    spot = []
    perpetual = []
    for index in range(2):
        open_time = BASE + index * STEP
        spot_price = 100 + index
        perp_price = 100.2 + index
        spot.append({
            "open_time": open_time,
            "close_time": open_time + STEP - 1,
            "open": spot_price,
            "high": spot_price + 1,
            "low": spot_price - 1,
            "close": spot_price + 0.5,
            "volume": 1000,
        })
        perpetual.append({
            "open_time": open_time,
            "close_time": open_time + STEP - 1,
            "open": perp_price,
            "high": perp_price + 1,
            "low": perp_price - 1,
            "close": perp_price + 0.5,
            "volume": 1000,
        })
    archived_at = (BASE + 2 * STEP + 1000) / 1000
    archive.append_klines(
        "spot", "BTCUSDT", "5m", spot, archived_at=archived_at,
    )
    archive.append_klines(
        "futures", "BTCUSDT", "5m", perpetual, archived_at=archived_at,
    )
    history = FundingArbitrageHistoryStore(str(funding_db))
    event_time = BASE + 150_000
    history.record_settlement_events("BTCUSDT", [{
        "timestamp_ms": event_time,
        "funding_rate": 0.001,
        "mark_price": 100.2,
        "spot_price": 100,
        "spot_price_timestamp_ms": event_time - 1000,
        "spot_price_source": "public_spot_ticker",
    }])
    history.close()


def test_borrow_rate_json_loader_rejects_duplicate_keys_and_non_list(tmp_path):
    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text('[{"timestamp_ms":1,"timestamp_ms":2}]', encoding="utf-8")
    with pytest.raises(ValueError, match="重复键"):
        _load_borrow_rates(str(duplicate))

    invalid = tmp_path / "invalid.json"
    invalid.write_text('{"rate_per_hour":0.001}', encoding="utf-8")
    with pytest.raises(ValueError, match="顶层必须是列表"):
        _load_borrow_rates(str(invalid))


def test_cli_builds_saves_and_idempotently_verifies_dataset(tmp_path, capsys):
    kline_db = tmp_path / "klines.sqlite3"
    funding_db = tmp_path / "funding.sqlite3"
    dataset_db = tmp_path / "datasets.sqlite3"
    borrow_file = tmp_path / "borrow.json"
    add_history(kline_db, funding_db)
    borrow_file.write_text(json.dumps([{
        "symbol": "BTCUSDT",
        "timestamp_ms": BASE + 1000,
        "rate_per_hour": 0.0001,
        "available": True,
        "available_notional_usdt": 500,
        "source": "borrow_archive",
    }]), encoding="utf-8")
    args = [
        "--symbol", "BTCUSDT",
        "--interval", "5m",
        "--start-time-ms", str(BASE),
        "--end-time-ms", str(BASE + 2 * STEP - 1),
        "--kline-db", str(kline_db),
        "--funding-db", str(funding_db),
        "--dataset-db", str(dataset_db),
        "--borrow-rates-json", str(borrow_file),
    ]

    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "success"
    assert first["saved_new_version"] is True
    assert first["candle_count"] == 2
    assert first["borrow_availability_coverage_candles"] == 2

    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["saved_new_version"] is False
    assert second["dataset_sha256"] == first["dataset_sha256"]


def test_cli_fails_closed_when_borrow_rates_json_is_invalid(tmp_path, capsys):
    kline_db = tmp_path / "klines.sqlite3"
    funding_db = tmp_path / "funding.sqlite3"
    add_history(kline_db, funding_db)
    borrow_file = tmp_path / "borrow.json"
    borrow_file.write_text('[{"rate_per_hour":-1}]', encoding="utf-8")

    result = main([
        "--symbol", "BTCUSDT",
        "--interval", "5m",
        "--start-time-ms", str(BASE),
        "--end-time-ms", str(BASE + 2 * STEP - 1),
        "--kline-db", str(kline_db),
        "--funding-db", str(funding_db),
        "--dataset-db", str(tmp_path / "datasets.sqlite3"),
        "--borrow-rates-json", str(borrow_file),
    ])

    assert result == 1
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "error"
