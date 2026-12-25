"""从 Binance Vision 分批导入 USD-M 月度 aggTrades；不把ID跳号误判为损坏。"""

from __future__ import annotations

import csv
import hashlib
import io
import math
import zipfile
from urllib.request import urlopen

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.agg_trade_archive import AggTradeArchiveStore

BASE_URL = "https://data.binance.vision/data/futures/um/monthly/aggTrades"
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024
MAX_ROWS = 20_000_000
DEFAULT_BATCH_SIZE = 5_000


def monthly_agg_trades_url(symbol, year, month):
    if (
        not isinstance(symbol, str) or not symbol
        or symbol != symbol.strip().upper()
        or not symbol.isalnum() or len(symbol) > 30
    ):
        raise ValueError("symbol必须是规范化交易对")
    if isinstance(year, bool) or not isinstance(year, int) or not 2017 <= year <= 2100:
        raise ValueError("year必须在2017到2100之间")
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("month必须在1到12之间")
    filename = f"{symbol}-aggTrades-{year:04d}-{month:02d}.zip"
    return f"{BASE_URL}/{symbol}/{filename}"


def download_monthly_agg_trades(
    symbol, year, month, *, opener=urlopen, timeout=60,
    max_download_bytes=MAX_DOWNLOAD_BYTES,
):
    url = monthly_agg_trades_url(symbol, year, month)
    if (
        isinstance(timeout, bool) or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout) or not 0 < timeout <= 180
    ):
        raise ValueError("timeout必须在0到180秒之间")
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
        raise ValueError("Binance Vision aggTrades文件超过下载大小上限")
    return payload


def _parse_row(row, symbol, line_number):
    if not isinstance(row, list) or len(row) < 7:
        raise ValueError(f"第{line_number}行aggTrade列数不足")
    try:
        trade_id = int(row[0])
        price = row[1]
        quantity = row[2]
        first_trade_id = int(row[3])
        last_trade_id = int(row[4])
        timestamp_ms = int(row[5])
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"第{line_number}行aggTrade字段无法解析") from None
    maker_text = str(row[6]).strip().lower()
    if maker_text not in {"true", "false"}:
        raise ValueError(f"第{line_number}行buyer_is_maker标记无效")
    if (
        trade_id < 0 or first_trade_id < 0 or last_trade_id < first_trade_id
        or timestamp_ms <= 0
    ):
        raise ValueError(f"第{line_number}行aggTrade编号或时间无效")
    return {
        "s": symbol, "a": trade_id, "T": timestamp_ms,
        "p": price, "q": quantity, "m": maker_text == "true",
    }


def _import_monthly_agg_trades_zip(
    payload, symbol, *, store=None, database_path="data/agg_trade_history.sqlite3",
    batch_size=DEFAULT_BATCH_SIZE,
    max_uncompressed_bytes=MAX_UNCOMPRESSED_BYTES,
    max_rows=MAX_ROWS,
):
    """流式解压CSV并按有界批次提交；中断后可安全重跑，重复记录幂等。"""
    if (
        not isinstance(symbol, str) or not symbol
        or symbol != symbol.strip().upper()
        or not symbol.isalnum() or len(symbol) > 30
    ):
        raise ValueError("symbol必须是规范化交易对")
    if not isinstance(payload, (bytes, bytearray)) or not payload:
        raise ValueError("ZIP数据必须是非空bytes")
    if len(payload) > MAX_DOWNLOAD_BYTES:
        raise ValueError("ZIP压缩文件超过大小上限")
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or not 1 <= batch_size <= 10_000:
        raise ValueError("batch_size必须在1到10000之间")
    if (
        isinstance(max_uncompressed_bytes, bool)
        or not isinstance(max_uncompressed_bytes, int)
        or not 1 <= max_uncompressed_bytes <= MAX_UNCOMPRESSED_BYTES
    ):
        raise ValueError("解压大小上限无效")
    if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= MAX_ROWS:
        raise ValueError("max_rows超出允许范围")
    archive_store = store or AggTradeArchiveStore(database_path)
    source_hash = hashlib.sha256(payload).hexdigest()
    batch = []
    rows_seen = inserted = duplicates = gap_count = 0
    first_id = last_id = previous_timestamp = None
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            files = [item for item in archive.infolist() if not item.is_dir()]
            if len(files) != 1 or not files[0].filename.lower().endswith(".csv"):
                raise ValueError("aggTrades ZIP必须且只能包含一个CSV文件")
            info = files[0]
            if info.file_size > max_uncompressed_bytes:
                raise ValueError("ZIP解压内容超过大小上限")
            with archive.open(info, "r") as binary:
                with io.TextIOWrapper(binary, encoding="utf-8", newline="") as stream:
                    reader = csv.reader(stream)
                    for line_number, row in enumerate(reader, start=1):
                        if line_number == 1 and row and row[0].strip().lower() in {"agg_trade_id", "aggregate tradeid"}:
                            continue
                        rows_seen += 1
                        if rows_seen > max_rows:
                            raise ValueError("aggTrades CSV行数超过上限")
                        event = _parse_row(row, symbol, line_number)
                        if last_id is not None and event["a"] <= last_id:
                            raise ValueError("aggTrades成交ID重复或倒退")
                        if previous_timestamp is not None and event["T"] < previous_timestamp:
                            raise ValueError("aggTrades成交时间倒退")
                        if first_id is None:
                            first_id = event["a"]
                        last_id = event["a"]
                        previous_timestamp = event["T"]
                        batch.append(event)
                        if len(batch) >= batch_size:
                            result = archive_store.append_events(
                                batch, expected_symbol=symbol,
                                source="binance_vision_monthly_aggTrades",
                            )
                            inserted += result["inserted"]
                            duplicates += result["duplicates"]
                            gap_count += result["id_gap_count"]
                            batch = []
            if batch:
                result = archive_store.append_events(
                    batch, expected_symbol=symbol,
                    source="binance_vision_monthly_aggTrades",
                )
                inserted += result["inserted"]
                duplicates += result["duplicates"]
                gap_count += result["id_gap_count"]
    except zipfile.BadZipFile:
        raise ValueError("Binance Vision aggTrades ZIP文件损坏") from None
    if rows_seen == 0:
        return {
            "status": "empty", "symbol": symbol, "rows": 0,
            "sha256": source_hash,
        }
    return {
        "status": "success", "symbol": symbol, "rows": rows_seen,
        "inserted": inserted, "duplicates": duplicates,
        "id_gap_count": gap_count,
        "first_trade_id": first_id, "last_trade_id": last_id,
        "sha256": source_hash,
    }


def import_monthly_agg_trades_zip(
    payload, symbol, *, store=None, database_path="data/agg_trade_history.sqlite3",
    batch_size=DEFAULT_BATCH_SIZE,
    max_uncompressed_bytes=MAX_UNCOMPRESSED_BYTES,
    max_rows=MAX_ROWS,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
):
    """在流式解压和所有有界批次写入期间登记活动租约。"""
    with activity_lease(
        activity_lock_database,
        "binance-vision-agg-trade-month-import",
    ):
        return _import_monthly_agg_trades_zip(
            payload, symbol, store=store, database_path=database_path,
            batch_size=batch_size,
            max_uncompressed_bytes=max_uncompressed_bytes,
            max_rows=max_rows,
        )


def archive_monthly_agg_trades(
    symbol, year, month, *, store=None,
    database_path="data/agg_trade_history.sqlite3", opener=urlopen,
    batch_size=DEFAULT_BATCH_SIZE,
):
    payload = download_monthly_agg_trades(
        symbol, year, month, opener=opener,
    )
    archive_store = store or AggTradeArchiveStore(database_path)
    result = import_monthly_agg_trades_zip(
        payload, symbol, store=archive_store, database_path=database_path,
        batch_size=batch_size,
    )
    filename = f"{symbol}-aggTrades-{year:04d}-{month:02d}.zip"
    manifest = archive_store.record_source_file(
        symbol, filename, result["sha256"], result["rows"],
        first_trade_id=result.get("first_trade_id"),
        last_trade_id=result.get("last_trade_id"),
    )
    return {**result, "year": year, "month": month, "manifest": manifest}
