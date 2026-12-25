"""从 Binance Vision 下载并校验月度公开 K 线 ZIP，写入现有 SQLite 归档。"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import zipfile
from datetime import datetime, timezone
from urllib.request import urlopen

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.kline_archive import KlineArchiveStore
from backend.market_data.kline_provider import SUPPORTED_INTERVALS

BASE_URLS = {
    "spot": "https://data.binance.vision/data/spot/monthly/klines",
    "futures": "https://data.binance.vision/data/futures/um/monthly/klines",
}
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_ROWS = 200_000
CSV_COLUMNS = 12


def monthly_klines_url(market, symbol, interval, year, month):
    """生成固定官方域名下的月度 K 线归档 URL。"""
    if market not in BASE_URLS:
        raise ValueError("market必须是spot或futures")
    if (
        not isinstance(symbol, str) or not symbol
        or symbol != symbol.strip().upper()
        or not symbol.isalnum() or len(symbol) > 30
    ):
        raise ValueError("symbol必须是规范化交易对")
    if interval not in SUPPORTED_INTERVALS:
        raise ValueError("不支持的K线周期")
    if isinstance(year, bool) or not isinstance(year, int) or not 2017 <= year <= 2100:
        raise ValueError("year必须在2017到2100之间")
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month必须在1到12之间")
    vision_interval = "1mo" if interval == "1M" else interval
    filename = f"{symbol}-{vision_interval}-{year:04d}-{month:02d}.zip"
    return f"{BASE_URLS[market]}/{symbol}/{vision_interval}/{filename}"


def _parse_csv_row(row, index):
    if not isinstance(row, list) or len(row) < CSV_COLUMNS:
        raise ValueError(f"第{index}行K线列数不足")
    try:
        open_time = int(row[0])
        close_time = int(row[6])
        values = [float(row[i]) for i in (1, 2, 3, 4, 5)]
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"第{index}行K线字段无法解析") from None
    open_is_microseconds = open_time >= 100_000_000_000_000
    close_is_microseconds = close_time >= 100_000_000_000_000
    if open_is_microseconds != close_is_microseconds:
        raise ValueError(f"第{index}行K线开盘/收盘时间单位不一致")
    if open_is_microseconds:
        # Binance Vision spot klines switched to microseconds from 2025-01-01;
        # the internal archive schema consistently stores milliseconds.
        open_time //= 1000
        close_time //= 1000
    if (
        open_time < 0 or close_time < open_time
        or any(not math.isfinite(value) for value in values)
    ):
        raise ValueError(f"第{index}行K线时间或数值无效")
    candle = {
        "open_time": open_time,
        "open": values[0],
        "high": values[1],
        "low": values[2],
        "close": values[3],
        "volume": values[4],
        "close_time": close_time,
    }
    if (
        candle["open"] <= 0 or candle["high"] <= 0
        or candle["low"] <= 0 or candle["close"] <= 0
        or candle["volume"] < 0
        or candle["high"] < max(candle["open"], candle["close"], candle["low"])
        or candle["low"] > min(candle["open"], candle["close"], candle["high"])
    ):
        raise ValueError(f"第{index}行K线OHLCV关系无效")
    return candle


def parse_monthly_klines_zip(
    payload, *, now_ms=None, max_rows=MAX_ROWS,
    max_uncompressed_bytes=MAX_UNCOMPRESSED_BYTES,
):
    """解析 Vision 月度 ZIP；拒绝损坏/超限归档，并排除尚未收盘K线。"""
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        raise ValueError("ZIP数据必须是非空bytes")
    if len(payload) > MAX_DOWNLOAD_BYTES:
        raise ValueError("ZIP压缩文件超过大小上限")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError("max_rows超出允许范围")
    if (
        isinstance(max_uncompressed_bytes, bool)
        or not isinstance(max_uncompressed_bytes, int)
        or not 1 <= max_uncompressed_bytes <= MAX_UNCOMPRESSED_BYTES
    ):
        raise ValueError("解压大小上限无效")
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms < 0:
        raise ValueError("now_ms必须是非负毫秒整数")
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            files = [item for item in archive.infolist() if not item.is_dir()]
            if len(files) != 1:
                raise ValueError("K线ZIP必须且只能包含一个CSV文件")
            info = files[0]
            if not info.filename.lower().endswith(".csv"):
                raise ValueError("K线ZIP成员必须是CSV文件")
            if info.file_size > max_uncompressed_bytes:
                raise ValueError("ZIP解压内容超过大小上限")
            rows = []
            with archive.open(info, "r") as binary:
                with io.TextIOWrapper(binary, encoding="utf-8", newline="") as stream:
                    reader = csv.reader(stream)
                    for index, row in enumerate(reader, start=1):
                        if index == 1 and row and row[0].strip().lower() in {"open_time", "open time"}:
                            continue
                        if index > max_rows:
                            raise ValueError("K线CSV行数超过上限")
                        candle = _parse_csv_row(row, index)
                        if candle["close_time"] < now_ms:
                            rows.append(candle)
            if not rows:
                return {"status": "empty", "klines": [], "count": 0}
            timestamps = [item["open_time"] for item in rows]
            if timestamps != sorted(set(timestamps)):
                raise ValueError("K线CSV存在重复或乱序时间戳")
            return {
                "status": "success",
                "klines": rows,
                "count": len(rows),
                "first_open_time": rows[0]["open_time"],
                "last_open_time": rows[-1]["open_time"],
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
    except zipfile.BadZipFile:
        raise ValueError("Binance Vision ZIP文件损坏") from None


def download_monthly_klines(
    market, symbol, interval, year, month, *,
    opener=urlopen, timeout=30, max_download_bytes=MAX_DOWNLOAD_BYTES,
):
    """从 Binance Vision 固定官方域名下载一个月度文件。"""
    url = monthly_klines_url(market, symbol, interval, year, month)
    if (
        isinstance(timeout, bool) or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout) or timeout <= 0 or timeout > 120
    ):
        raise ValueError("timeout必须在0到120秒之间")
    if (
        isinstance(max_download_bytes, bool)
        or not isinstance(max_download_bytes, int)
        or not 1 <= max_download_bytes <= MAX_DOWNLOAD_BYTES
    ):
        raise ValueError("max_download_bytes超出允许范围")
    with opener(url, timeout=timeout) as response:
        payload = response.read(max_download_bytes + 1)
    if not isinstance(payload, bytes) or not payload:
        raise ValueError("Binance Vision返回空文件")
    if len(payload) > max_download_bytes:
        raise ValueError("Binance Vision文件超过下载大小上限")
    return payload


def _archive_monthly_klines(
    market, symbol, interval, year, month, *,
    store=None, database_path="data/market_history.sqlite3",
    opener=urlopen, now_ms=None,
):
    """下载、解析、归档并核验一个月度历史K线文件。"""
    payload = download_monthly_klines(
        market, symbol, interval, year, month, opener=opener,
    )
    parsed = parse_monthly_klines_zip(payload, now_ms=now_ms)
    if parsed["status"] == "empty":
        return {
            "status": "empty", "market": market, "symbol": symbol,
            "interval": interval, "year": year, "month": month,
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
    archive_store = store or KlineArchiveStore(database_path)
    archived = archive_store.append_klines(
        market, symbol, interval, parsed["klines"],
        source="binance_vision_monthly",
    )
    verification = archive_store.verify_integrity()
    return {
        "status": "success" if verification.get("valid") else "error",
        "market": market, "symbol": symbol, "interval": interval,
        "year": year, "month": month, "archive": archived,
        "sha256": parsed["sha256"], "verification": verification,
    }


def archive_monthly_klines(
    market, symbol, interval, year, month, *,
    store=None, database_path="data/market_history.sqlite3",
    opener=urlopen, now_ms=None,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
):
    """在Vision月度K线下载、解析、写入和校验期间登记活动租约。"""
    with activity_lease(
        activity_lock_database,
        "binance-vision-kline-month-import",
    ):
        return _archive_monthly_klines(
            market, symbol, interval, year, month,
            store=store, database_path=database_path,
            opener=opener, now_ms=now_ms,
        )
