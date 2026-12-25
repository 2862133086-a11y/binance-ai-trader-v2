import csv
import io
import zipfile

import pytest

from backend.market_data.archive_activity_guard import retention_guard

from backend.market_data.binance_vision_archive import (
    archive_monthly_klines,
    download_monthly_klines,
    monthly_klines_url,
    parse_monthly_klines_zip,
)


def _zip_rows(rows, name="BTCUSDT-1m-2024-01.csv"):
    raw = io.StringIO()
    writer = csv.writer(raw)
    writer.writerow([
        "open_time", "open", "high", "low", "close", "volume",
        "close_time", "quote_volume", "trades", "taker_base",
        "taker_quote", "ignore",
    ])
    writer.writerows(rows)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, raw.getvalue())
    return buffer.getvalue()


def _row(open_time, close_time):
    return [open_time, "100", "102", "99", "101", "10",
            close_time, "1000", "20", "5", "500", "0"]


def test_monthly_url_uses_only_official_binance_vision_hosts():
    assert monthly_klines_url(
        "futures", "BTCUSDT", "1m", 2024, 1,
    ) == (
        "https://data.binance.vision/data/futures/um/monthly/klines/"
        "BTCUSDT/1m/BTCUSDT-1m-2024-01.zip"
    )
    with pytest.raises(ValueError):
        monthly_klines_url("other", "BTCUSDT", "1m", 2024, 1)
    assert monthly_klines_url(
        "spot", "BTCUSDT", "1M", 2024, 1,
    ).endswith("/BTCUSDT/1mo/BTCUSDT-1mo-2024-01.zip")
    with pytest.raises(ValueError):
        monthly_klines_url("spot", "../BTCUSDT", "1m", 2024, 1)


def test_parse_monthly_zip_excludes_unclosed_candle_and_hashes_source():
    payload = _zip_rows([_row(0, 59_999), _row(60_000, 119_999)])
    result = parse_monthly_klines_zip(payload, now_ms=100_000)
    assert result["status"] == "success"
    assert result["count"] == 1
    assert result["klines"][0]["open_time"] == 0
    assert len(result["sha256"]) == 64



def test_parse_spot_microsecond_timestamps_normalizes_to_milliseconds():
    payload = _zip_rows([_row(
        1_704_067_200_000_000, 1_704_067_259_999_999,
    )])
    result = parse_monthly_klines_zip(
        payload, now_ms=1_704_067_260_000,
    )
    assert result["status"] == "success"
    assert result["klines"][0]["open_time"] == 1_704_067_200_000
    assert result["klines"][0]["close_time"] == 1_704_067_259_999


def test_parse_monthly_zip_rejects_mixed_timestamp_units():
    payload = _zip_rows([_row(
        1_704_067_200_000_000, 1_704_067_259_999,
    )])
    with pytest.raises(ValueError, match="时间单位不一致"):
        parse_monthly_klines_zip(payload, now_ms=1_704_067_260_000)

def test_parse_monthly_zip_rejects_corruption_duplicate_and_invalid_ohlc():
    with pytest.raises(ValueError, match="损坏"):
        parse_monthly_klines_zip(b"not a zip")
    duplicate = _zip_rows([_row(0, 59_999), _row(0, 59_999)])
    with pytest.raises(ValueError, match="重复或乱序"):
        parse_monthly_klines_zip(duplicate, now_ms=100_000)
    invalid = _zip_rows([[0, "100", "90", "99", "101", "1",
                          59_999, "1", "1", "1", "1", "0"]])
    with pytest.raises(ValueError, match="OHLCV关系"):
        parse_monthly_klines_zip(invalid, now_ms=100_000)


def test_parse_monthly_zip_enforces_row_and_uncompressed_limits():
    payload = _zip_rows([_row(0, 59_999), _row(60_000, 119_999)])
    with pytest.raises(ValueError, match="行数"):
        parse_monthly_klines_zip(payload, now_ms=200_000, max_rows=1)
    with pytest.raises(ValueError, match="解压内容"):
        parse_monthly_klines_zip(
            payload, now_ms=200_000, max_uncompressed_bytes=1,
        )


def test_download_monthly_zip_is_bounded_and_uses_validated_url():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            assert size == 1025
            return b"zip"

    seen = {}

    def opener(url, timeout):
        seen.update(url=url, timeout=timeout)
        return Response()

    assert download_monthly_klines(
        "spot", "BTCUSDT", "1m", 2024, 1,
        opener=opener, max_download_bytes=1024,
    ) == b"zip"
    assert seen["url"].startswith("https://data.binance.vision/")
    assert seen["timeout"] == 30


def test_archive_monthly_klines_persists_with_source_and_integrity():
    class Store:
        def __init__(self):
            self.args = None

        def append_klines(self, *args, **kwargs):
            self.args = (args, kwargs)
            return {"inserted": len(args[3]), "duplicates": 0}

        def verify_integrity(self):
            return {"valid": True}

    payload = _zip_rows([_row(0, 59_999)])
    store = Store()

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return payload

    result = archive_monthly_klines(
        "spot", "BTCUSDT", "1m", 2024, 1,
        store=store, opener=lambda *args, **kwargs: Response(),
        now_ms=100_000,
    )
    assert result["status"] == "success"
    assert store.args[1]["source"] == "binance_vision_monthly"
    assert result["verification"]["valid"] is True


def test_vision_kline_import_refuses_to_overlap_retention(tmp_path):
    coordination_db = str(tmp_path / "archive-activity.sqlite3")
    payload = _zip_rows([_row(0, 59_999)])

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size):
            return payload

    with retention_guard(coordination_db):
        with pytest.raises(RuntimeError, match="历史数据正在清理"):
            archive_monthly_klines(
                "spot", "BTCUSDT", "1m", 2024, 1,
                opener=lambda *args, **kwargs: Response(),
                now_ms=100_000,
                activity_lock_database=coordination_db,
            )
