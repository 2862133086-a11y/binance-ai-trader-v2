"""同步现货/永续K线、资金费事件与借币利率数据集。

严格按时间戳对齐，不前向填充缺失K线；数据集内容以SHA-256形成不可变版本。
"""
import bisect
import hashlib
import json
import math
import sqlite3
import statistics
import time
from contextlib import contextmanager

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from pathlib import Path

_MAX_CANDLES = 100_000
_MAX_DATASET_BYTES = 100 * 1024 * 1024


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _timestamp(value):
    return (
        isinstance(value, int) and not isinstance(value, bool)
        and 0 < value <= 9_223_372_036_854_775_807
    )


def _json(value, label):
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{label}无法规范化") from None


def _digest(value, label):
    return hashlib.sha256(_json(value, label).encode("utf-8")).hexdigest()


def _normalize_borrow_rates(symbol, snapshots):
    if snapshots is None:
        return []
    if not isinstance(snapshots, list) or len(snapshots) > _MAX_CANDLES:
        raise ValueError("borrow_rate_snapshots必须是最多100000条的列表")
    result = []
    previous = 0
    for index, item in enumerate(snapshots):
        if not isinstance(item, dict):
            raise ValueError(f"第{index + 1}条借币利率快照格式无效")
        timestamp = item.get("timestamp_ms")
        rate = item.get("rate_per_hour")
        source = item.get("source")
        available = item.get("available")
        available_notional = item.get("available_notional_usdt")
        if (
            item.get("symbol", symbol) != symbol
            or not _timestamp(timestamp)
            or timestamp <= previous
            or not _finite(rate)
            or rate < 0
            or not isinstance(source, str)
            or not source.strip()
            or (available is not None and not isinstance(available, bool))
            or (
                available_notional is not None
                and (
                    not _finite(available_notional)
                    or available_notional < 0
                    or (available is True and available_notional <= 0)
                    or (available is False and available_notional > 0)
                )
            )
        ):
            raise ValueError(f"第{index + 1}条借币利率快照无效或未按时间排序")
        result.append({
            "symbol": symbol,
            "timestamp_ms": timestamp,
            "rate_per_hour": float(rate),
            "available": available,
            "available_notional_usdt": (
                None if available_notional is None
                else float(available_notional)
            ),
            "source": source.strip(),
        })
        previous = timestamp
    return result


def _build_synchronized_funding_dataset(
    kline_store,
    funding_history_store,
    *,
    symbol,
    interval,
    start_time_ms,
    end_time_ms,
    borrow_rate_snapshots=None,
    max_spot_price_age_ms=5_000,
    max_borrow_rate_age_ms=86_400_000,
    limit=100_000,
):
    """构造严格同步的现货/永续历史数据集。"""
    if (
        not isinstance(symbol, str) or not symbol
        or symbol != symbol.strip().upper()
        or not symbol.isalnum() or len(symbol) > 30
    ):
        raise ValueError("symbol必须是规范化交易对")
    if not isinstance(interval, str) or not interval:
        raise ValueError("interval无效")
    if not _timestamp(start_time_ms) or not _timestamp(end_time_ms) or start_time_ms > end_time_ms:
        raise ValueError("数据集时间范围无效")
    if (
        isinstance(max_spot_price_age_ms, bool)
        or not isinstance(max_spot_price_age_ms, int)
        or not 1 <= max_spot_price_age_ms <= 60_000
    ):
        raise ValueError("max_spot_price_age_ms必须在1到60000之间")
    if (
        isinstance(max_borrow_rate_age_ms, bool)
        or not isinstance(max_borrow_rate_age_ms, int)
        or not 0 <= max_borrow_rate_age_ms <= 7 * 86_400_000
    ):
        raise ValueError("max_borrow_rate_age_ms必须在0到7天之间")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_CANDLES:
        raise ValueError("limit必须在1到100000之间")
    if kline_store is None or funding_history_store is None:
        raise ValueError("必须提供K线归档和资金费历史存储")

    spot = kline_store.query_klines(
        "spot", symbol, interval,
        start_time_ms=start_time_ms, end_time_ms=end_time_ms, limit=limit,
    )
    perpetual = kline_store.query_klines(
        "futures", symbol, interval,
        start_time_ms=start_time_ms, end_time_ms=end_time_ms, limit=limit,
    )
    if len(spot) >= limit or len(perpetual) >= limit:
        raise ValueError("K线查询达到limit上限，可能被截断；请缩小时间范围")
    spot = [
        row for row in spot
        if start_time_ms <= row.get("open_time", -1)
        and row.get("close_time", end_time_ms + 1) <= end_time_ms
    ]
    perpetual = [
        row for row in perpetual
        if start_time_ms <= row.get("open_time", -1)
        and row.get("close_time", end_time_ms + 1) <= end_time_ms
    ]
    if not spot or not perpetual:
        raise ValueError("查询区间没有完整的现货/永续K线")
    if len(spot) != len(perpetual):
        raise ValueError("现货与永续K线数量不一致，拒绝前向填充")
    spot_times = [row.get("open_time") for row in spot]
    perpetual_times = [row.get("open_time") for row in perpetual]
    if spot_times != perpetual_times or len(set(spot_times)) != len(spot_times):
        raise ValueError("现货与永续K线开盘时间不完全对齐")

    borrow_rates = _normalize_borrow_rates(symbol, borrow_rate_snapshots)
    borrow_times = [row["timestamp_ms"] for row in borrow_rates]
    synchronized = []
    basis_values = []
    for index, (spot_row, perp_row) in enumerate(zip(spot, perpetual)):
        if (
            spot_row.get("close_time") != perp_row.get("close_time")
            or not isinstance(spot_row.get("close_time"), int)
            or spot_row["close_time"] < spot_row["open_time"]
        ):
            raise ValueError(f"第{index + 1}根现货/永续K线收盘边界不一致")
        for row in (spot_row, perp_row):
            if not all(
                _finite(row.get(field)) and row[field] > 0
                for field in ("open", "high", "low", "close")
            ):
                raise ValueError(f"第{index + 1}根K线价格无效")
        basis = {
            "open_rate": float(perp_row["open"]) / float(spot_row["open"]) - 1,
            "high_envelope_rate": float(perp_row["high"]) / float(spot_row["low"]) - 1,
            "low_envelope_rate": float(perp_row["low"]) / float(spot_row["high"]) - 1,
            "close_rate": float(perp_row["close"]) / float(spot_row["close"]) - 1,
        }
        if not all(math.isfinite(value) for value in basis.values()):
            raise ValueError(f"第{index + 1}根K线基差计算溢出")
        close_time = spot_row["close_time"]
        rate_index = bisect.bisect_right(borrow_times, close_time) - 1
        borrow = (
            borrow_rates[rate_index]
            if rate_index >= 0
            and close_time - borrow_rates[rate_index]["timestamp_ms"] <= max_borrow_rate_age_ms
            else None
        )
        synchronized.append({
            "open_time": spot_row["open_time"],
            "close_time": close_time,
            "spot": dict(spot_row),
            "perpetual": dict(perp_row),
            "basis": basis,
            "borrow_rate_per_hour": borrow["rate_per_hour"] if borrow else None,
            "borrow_rate_timestamp_ms": borrow["timestamp_ms"] if borrow else None,
            "borrow_rate_source": borrow["source"] if borrow else None,
            "borrow_available": borrow["available"] if borrow else None,
            "borrow_available_notional_usdt": (
                borrow["available_notional_usdt"] if borrow else None
            ),
            "funding_events": [],
        })
        basis_values.append(basis["close_rate"])

    first_open = synchronized[0]["open_time"]
    last_close = synchronized[-1]["close_time"]
    if any(item["timestamp_ms"] > last_close for item in borrow_rates):
        raise ValueError("借币利率快照包含数据集结束时间之后的数据")
    funding_events = funding_history_store.load_settlement_events(
        symbol, start_time_ms=first_open, end_time_ms=last_close,
    )
    event_times = []
    event_borrow_covered = 0
    for index, event in enumerate(funding_events):
        timestamp = event.get("timestamp_ms")
        spot_timestamp = event.get("spot_price_timestamp_ms")
        if (
            not _timestamp(timestamp)
            or not _timestamp(spot_timestamp)
            or not 0 <= timestamp - spot_timestamp <= max_spot_price_age_ms
            or not _finite(event.get("funding_rate"))
            or abs(event["funding_rate"]) > 0.05
            or not _finite(event.get("mark_price"))
            or event["mark_price"] <= 0
            or not _finite(event.get("spot_price"))
            or event["spot_price"] <= 0
            or not isinstance(event.get("spot_price_source"), str)
            or not event["spot_price_source"].strip()
        ):
            raise ValueError(f"第{index + 1}个资金费事件的时间或价格质量不合格")
        candle_index = bisect.bisect_right(spot_times, timestamp) - 1
        if candle_index < 0 or timestamp > synchronized[candle_index]["close_time"]:
            raise ValueError(f"资金费事件{timestamp}无法映射到完整同步K线")
        rate_index = bisect.bisect_right(borrow_times, timestamp) - 1
        borrow = (
            borrow_rates[rate_index]
            if rate_index >= 0
            and timestamp - borrow_rates[rate_index]["timestamp_ms"] <= max_borrow_rate_age_ms
            else None
        )
        event_row = {
            **event,
            "borrow_rate_per_hour": borrow["rate_per_hour"] if borrow else None,
            "borrow_rate_timestamp_ms": borrow["timestamp_ms"] if borrow else None,
            "borrow_rate_source": borrow["source"] if borrow else None,
            "borrow_available": borrow["available"] if borrow else None,
            "borrow_available_notional_usdt": (
                borrow["available_notional_usdt"] if borrow else None
            ),
        }
        synchronized[candle_index]["funding_events"].append(event_row)
        event_times.append(timestamp)
        event_borrow_covered += borrow is not None
    if event_times != sorted(set(event_times)):
        raise ValueError("资金费事件时间重复或未按时间排序")

    candle_borrow_coverage = sum(
        row["borrow_rate_per_hour"] is not None for row in synchronized
    )
    metadata = {
        "symbol": symbol,
        "interval": interval,
        "start_time_ms": first_open,
        "end_time_ms": last_close,
        "requested_start_time_ms": start_time_ms,
        "requested_end_time_ms": end_time_ms,
        "candle_count": len(synchronized),
        "funding_event_count": len(funding_events),
        "borrow_rate_snapshot_count": len(borrow_rates),
        "borrow_rate_coverage_candles": candle_borrow_coverage,
        "borrow_rate_coverage_percent": round(
            candle_borrow_coverage / len(synchronized) * 100, 6
        ),
        "borrow_availability_coverage_candles": sum(
            row["borrow_available"] is not None for row in synchronized
        ),
        "funding_event_borrow_rate_coverage": event_borrow_covered,
        "basis_close_summary": {
            "minimum": min(basis_values),
            "maximum": max(basis_values),
            "mean": math.fsum(basis_values) / len(basis_values),
            "median": statistics.median(basis_values),
        },
        "spot_kline_sha256": _digest(spot, "spot_klines"),
        "perpetual_kline_sha256": _digest(perpetual, "perpetual_klines"),
        "funding_events_sha256": _digest(funding_events, "funding_events"),
        "borrow_rates_sha256": _digest(borrow_rates, "borrow_rates"),
        "alignment": "exact_open_and_close_timestamp",
        "missing_candle_policy": "reject_no_forward_fill",
        "basis_extreme_policy": "cross_market_price_envelope",
    }
    core = {"metadata": metadata, "candles": synchronized}
    digest = _digest(core, "synchronized_funding_dataset")
    return {
        "status": "success",
        "dataset_sha256": digest,
        **core,
        "quality": {
            "valid": True,
            "exactly_aligned": True,
            "missing_candles_filled": 0,
            "funding_event_count": len(funding_events),
            "borrow_rate_coverage_percent": metadata["borrow_rate_coverage_percent"],
            "borrow_availability_coverage_candles": metadata[
                "borrow_availability_coverage_candles"
            ],
        },
    }


def build_synchronized_funding_dataset(
    kline_store,
    funding_history_store,
    *,
    symbol,
    interval,
    start_time_ms,
    end_time_ms,
    borrow_rate_snapshots=None,
    max_spot_price_age_ms=5_000,
    max_borrow_rate_age_ms=86_400_000,
    limit=100_000,
    activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
):
    """在读取归档和构建研究数据集期间登记跨进程活动租约。"""
    with activity_lease(
        activity_lock_database,
        "synchronized-funding-dataset",
    ):
        return _build_synchronized_funding_dataset(
            kline_store,
            funding_history_store,
            symbol=symbol,
            interval=interval,
            start_time_ms=start_time_ms,
            end_time_ms=end_time_ms,
            borrow_rate_snapshots=borrow_rate_snapshots,
            max_spot_price_age_ms=max_spot_price_age_ms,
            max_borrow_rate_age_ms=max_borrow_rate_age_ms,
            limit=limit,
        )


class SynchronizedFundingDatasetStore:
    """不可变的同步资金费率数据集版本存储。"""

    def __init__(self, database_path="data/funding_datasets.sqlite3"):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS synchronized_funding_datasets (
                    dataset_sha256 TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    start_time_ms INTEGER NOT NULL,
                    end_time_ms INTEGER NOT NULL,
                    candle_count INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_synchronized_funding_datasets_lookup
                ON synchronized_funding_datasets(symbol, interval, start_time_ms)
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    def save(self, dataset, *, created_at=None):
        if not isinstance(dataset, dict) or dataset.get("status") != "success":
            raise ValueError("只能保存成功构建的数据集")
        metadata = dataset.get("metadata")
        candles = dataset.get("candles")
        if not isinstance(metadata, dict) or not isinstance(candles, list) or not candles:
            raise ValueError("数据集元数据或K线列表无效")
        core = {"metadata": metadata, "candles": candles}
        digest = _digest(core, "synchronized_funding_dataset")
        if digest != dataset.get("dataset_sha256"):
            raise ValueError("数据集SHA-256与内容不一致")
        payload = _json(core, "synchronized_funding_dataset")
        if len(payload.encode("utf-8")) > _MAX_DATASET_BYTES:
            raise ValueError("数据集超过100MiB存储上限")
        if created_at is None:
            created_at = time.time()
        if not _finite(created_at) or created_at < 0:
            raise ValueError("created_at无效")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT payload_json FROM synchronized_funding_datasets WHERE dataset_sha256=?",
                (digest,),
            ).fetchone()
            if existing is not None:
                if existing["payload_json"] != payload:
                    raise ValueError("数据集哈希冲突")
                db.commit()
                return {
                    "status": "success", "dataset_sha256": digest,
                    "inserted": False, "candle_count": len(candles),
                }
            db.execute(
                """INSERT INTO synchronized_funding_datasets
                   (dataset_sha256, symbol, interval, start_time_ms, end_time_ms,
                    candle_count, payload_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    digest, metadata["symbol"], metadata["interval"],
                    metadata["start_time_ms"], metadata["end_time_ms"],
                    len(candles), payload, float(created_at),
                ),
            )
            db.commit()
        return {
            "status": "success", "dataset_sha256": digest,
            "inserted": True, "candle_count": len(candles),
        }

    def load(self, dataset_sha256):
        if (
            not isinstance(dataset_sha256, str)
            or len(dataset_sha256) != 64
            or any(char not in "0123456789abcdef" for char in dataset_sha256)
        ):
            raise ValueError("dataset_sha256无效")
        with self._connect() as db:
            row = db.execute(
                "SELECT payload_json FROM synchronized_funding_datasets WHERE dataset_sha256=?",
                (dataset_sha256,),
            ).fetchone()
        if row is None:
            return None
        try:
            core = json.loads(row["payload_json"])
        except (TypeError, ValueError):
            raise ValueError("数据集存储内容无法解析") from None
        if (
            not isinstance(core, dict)
            or not isinstance(core.get("metadata"), dict)
            or not isinstance(core.get("candles"), list)
            or _digest(core, "synchronized_funding_dataset") != dataset_sha256
        ):
            raise ValueError("数据集内容哈希校验失败")
        return {"status": "success", "dataset_sha256": dataset_sha256, **core}

    def list_versions(self, symbol, interval, *, limit=100):
        if (
            not isinstance(symbol, str) or not symbol
            or symbol != symbol.strip().upper() or not symbol.isalnum()
        ):
            raise ValueError("symbol无效")
        if not isinstance(interval, str) or not interval:
            raise ValueError("interval无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit必须在1到1000之间")
        with self._connect() as db:
            rows = db.execute(
                """SELECT dataset_sha256, start_time_ms, end_time_ms,
                          candle_count, created_at
                   FROM synchronized_funding_datasets
                   WHERE symbol=? AND interval=?
                   ORDER BY created_at DESC LIMIT ?""",
                (symbol, interval, limit),
            ).fetchall()
        return [dict(row) for row in rows]
