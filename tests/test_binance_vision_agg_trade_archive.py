import csv
import io
import json
import zipfile
from urllib.error import HTTPError

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.binance_vision_agg_trade_archive import (
    download_monthly_agg_trades,
    import_monthly_agg_trades_zip,
    monthly_agg_trades_url,
)
from backend.market_data.binance_vision_agg_trade_archive_cli import main


def _zip_rows(rows):
    raw = io.StringIO()
    writer = csv.writer(raw)
    writer.writerow([
        "agg_trade_id", "price", "quantity", "first_trade_id",
        "last_trade_id", "timestamp", "was_buyer_maker",
    ])
    writer.writerows(rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BTCUSDT-aggTrades-2024-01.csv", raw.getvalue())
    return buffer.getvalue()


def _row(trade_id, timestamp=None, maker="false"):
    return [trade_id, "100", "0.1", trade_id * 2, trade_id * 2 + 1,
            timestamp or 1_700_000_000_000 + trade_id, maker]


def test_vision_aggtrade_url_is_fixed_to_usdm_official_path():
    assert monthly_agg_trades_url("BTCUSDT", 2024, 1) == (
        "https://data.binance.vision/data/futures/um/monthly/aggTrades/"
        "BTCUSDT/BTCUSDT-aggTrades-2024-01.zip"
    )
    with pytest.raises(ValueError):
        monthly_agg_trades_url("../BTCUSDT", 2024, 1)


def test_import_monthly_aggtrades_is_chunked_idempotent_and_preserves_gaps(tmp_path):
    from backend.market_data.agg_trade_archive import AggTradeArchiveStore

    store = AggTradeArchiveStore(tmp_path / "agg.sqlite3")
    payload = _zip_rows([_row(10), _row(12), _row(13)])
    first = import_monthly_agg_trades_zip(
        payload, "BTCUSDT", store=store, batch_size=2,
    )
    assert first["rows"] == 3
    assert first["inserted"] == 3
    assert first["id_gap_count"] == 1
    assert store.latest_trade_id("BTCUSDT") == 13
    again = import_monthly_agg_trades_zip(
        payload, "BTCUSDT", store=store, batch_size=2,
    )
    assert again["duplicates"] == 3
    assert store.verify_integrity()["valid"] is True


def test_import_monthly_aggtrades_rejects_bad_order_or_maker_marker():
    with pytest.raises(ValueError, match="重复或倒退"):
        import_monthly_agg_trades_zip(
            _zip_rows([_row(12), _row(11)]), "BTCUSDT",
        )
    with pytest.raises(ValueError, match="buyer_is_maker"):
        import_monthly_agg_trades_zip(
            _zip_rows([_row(12, maker="maybe")]), "BTCUSDT",
        )


def test_import_monthly_aggtrades_rejects_bad_zip_and_size_limits():
    with pytest.raises(ValueError, match="损坏"):
        import_monthly_agg_trades_zip(b"bad zip", "BTCUSDT")
    payload = _zip_rows([_row(10)])
    with pytest.raises(ValueError, match="解压内容"):
        import_monthly_agg_trades_zip(
            payload, "BTCUSDT", max_uncompressed_bytes=1,
        )


def test_download_monthly_aggtrades_is_bounded():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            assert size == 1025
            return b"zip"

    result = download_monthly_agg_trades(
        "BTCUSDT", 2024, 1,
        opener=lambda *args, **kwargs: Response(),
        max_download_bytes=1024,
    )
    assert result == b"zip"


def test_vision_aggtrade_cli_reports_missing_month_and_limits_range(capsys):
    calls = []

    def archive_func(symbol, year, month, **kwargs):
        calls.append((year, month))
        if month == 2:
            raise HTTPError("url", 404, "missing", {}, None)
        return {"status": "success"}

    result = main([
        "--symbol", "BTCUSDT", "--start-month", "2024-01",
        "--end-month", "2024-03",
    ], archive_func=archive_func)
    payload = json.loads(capsys.readouterr().out)
    assert result == 0
    assert calls == [(2024, 1), (2024, 2), (2024, 3)]
    assert payload["months_not_available"] == 1

    with pytest.raises(SystemExit):
        main([
            "--symbol", "BTCUSDT", "--start-month", "2010-01",
            "--end-month", "2025-01",
        ])


def test_vision_aggtrade_import_refuses_to_overlap_retention(tmp_path):
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    payload = _zip_rows([_row(10)])
    with retention_guard(coordination_db):
        with pytest.raises(RuntimeError, match="历史数据正在清理"):
            import_monthly_agg_trades_zip(
                payload,
                "BTCUSDT",
                activity_lock_database=coordination_db,
            )
