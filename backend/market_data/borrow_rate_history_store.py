"""公开/外部来源的历史现货借币利率与可借额度快照存储。

仅保存带时间戳和来源的历史研究数据，不访问账户、不发起借币。
"""

import hashlib
import json
import math
import sqlite3
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)


_MAX_BATCH = 100_000


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_symbol(value):
    return (
        isinstance(value, str)
        and bool(value)
        and value == value.strip().upper()
        and value.isalnum()
        and len(value) <= 30
    )


def _timestamp(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value <= 9_223_372_036_854_775_807
    )


def _payload_hash(item):
    encoded = json.dumps(
        item,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


class BorrowRateHistoryStore:
    """按交易对和时间戳保存借币利率及可借额度历史快照。"""

    def __init__(
        self,
        database_path="data/borrow_rate_history.sqlite3",
        *,
        activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE,
    ):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        if (
            not isinstance(activity_lock_database, (str, Path))
            or not str(activity_lock_database).strip()
        ):
            raise ValueError("activity_lock_database不能为空")
        self.database_path = str(Path(database_path).expanduser())
        self.activity_lock_database = str(
            Path(activity_lock_database).expanduser()
        )
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS borrow_rate_snapshots (
                    symbol TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    rate_per_hour REAL NOT NULL CHECK(rate_per_hour >= 0),
                    available INTEGER NOT NULL CHECK(available IN (0, 1)),
                    available_notional_usdt REAL,
                    source TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    recorded_at REAL NOT NULL,
                    PRIMARY KEY(symbol, timestamp_ms)
                );
                CREATE INDEX IF NOT EXISTS idx_borrow_rate_snapshots_time
                    ON borrow_rate_snapshots(symbol, timestamp_ms);
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(
            self.database_path,
            timeout=5.0,
            isolation_level=None,
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    def record_snapshots(self, symbol, snapshots, *, recorded_at=None):
        if not _valid_symbol(symbol):
            raise ValueError("symbol必须是规范化交易对")
        if not isinstance(snapshots, list) or not 1 <= len(snapshots) <= _MAX_BATCH:
            raise ValueError("snapshots必须是1到100000条的列表")
        if recorded_at is None:
            recorded_at = time.time()
        if not _finite(recorded_at) or recorded_at < 0:
            raise ValueError("recorded_at无效")

        normalized = []
        previous_timestamp = 0
        for index, snapshot in enumerate(snapshots):
            if not isinstance(snapshot, dict):
                raise ValueError(f"第{index + 1}条借币快照格式无效")
            timestamp = snapshot.get("timestamp_ms")
            rate = snapshot.get("rate_per_hour")
            available = snapshot.get("available")
            available_notional = snapshot.get("available_notional_usdt")
            source = snapshot.get("source")
            if snapshot.get("symbol", symbol) != symbol:
                raise ValueError(f"第{index + 1}条借币快照交易对不匹配")
            if not _timestamp(timestamp) or timestamp <= previous_timestamp:
                raise ValueError(f"第{index + 1}条借币快照时间戳无效或未严格排序")
            if not _finite(rate) or not 0 <= rate <= 0.05:
                raise ValueError(f"第{index + 1}条借币小时利率无效")
            if not isinstance(available, bool):
                raise ValueError(f"第{index + 1}条借币可用状态必须是布尔值")
            if available_notional is not None:
                if not _finite(available_notional) or available_notional < 0:
                    raise ValueError(f"第{index + 1}条可借名义金额无效")
                if available and available_notional <= 0:
                    raise ValueError(f"第{index + 1}条标记可借时额度必须大于零")
                if not available and available_notional > 0:
                    raise ValueError(f"第{index + 1}条标记不可借时额度不能为正")
            if not isinstance(source, str) or not source.strip() or len(source) > 128:
                raise ValueError(f"第{index + 1}条借币数据来源无效")
            item = {
                "symbol": symbol,
                "timestamp_ms": timestamp,
                "rate_per_hour": float(rate),
                "available": available,
                "available_notional_usdt": (
                    None if available_notional is None else float(available_notional)
                ),
                "source": source.strip(),
            }
            normalized.append((item, _payload_hash(item)))
            previous_timestamp = timestamp

        inserted = 0
        duplicates = 0
        with activity_lease(
            self.activity_lock_database,
            task_id=f"borrow-rate-history:write:{symbol}",
        ), self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item, digest in normalized:
                existing = db.execute(
                    """SELECT payload_sha256 FROM borrow_rate_snapshots
                       WHERE symbol=? AND timestamp_ms=?""",
                    (symbol, item["timestamp_ms"]),
                ).fetchone()
                if existing is not None:
                    if existing["payload_sha256"] != digest:
                        raise ValueError(
                            f"借币历史快照内容冲突：{symbol}/{item['timestamp_ms']}"
                        )
                    duplicates += 1
                    continue
                db.execute(
                    """INSERT INTO borrow_rate_snapshots
                       (symbol, timestamp_ms, rate_per_hour, available,
                        available_notional_usdt, source, payload_sha256, recorded_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        symbol,
                        item["timestamp_ms"],
                        item["rate_per_hour"],
                        int(item["available"]),
                        item["available_notional_usdt"],
                        item["source"],
                        digest,
                        float(recorded_at),
                    ),
                )
                inserted += 1
            db.commit()
        return {
            "status": "success",
            "symbol": symbol,
            "inserted": inserted,
            "duplicates": duplicates,
            "total": inserted + duplicates,
        }

    def load_snapshots(
        self,
        symbol,
        *,
        start_time_ms,
        end_time_ms,
        limit=100_000,
    ):
        if not _valid_symbol(symbol):
            raise ValueError("symbol必须是规范化交易对")
        if (
            not _timestamp(start_time_ms)
            or not _timestamp(end_time_ms)
            or start_time_ms > end_time_ms
        ):
            raise ValueError("借币历史查询时间范围无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_BATCH:
            raise ValueError("limit必须在1到100000之间")
        with activity_lease(
            self.activity_lock_database,
            task_id=f"borrow-rate-history:read:{symbol}",
        ), self._connect() as db:
            rows = db.execute(
                """SELECT timestamp_ms, rate_per_hour, available,
                          available_notional_usdt, source
                   FROM borrow_rate_snapshots
                   WHERE symbol=? AND timestamp_ms>=? AND timestamp_ms<=?
                   ORDER BY timestamp_ms ASC LIMIT ?""",
                (symbol, start_time_ms, end_time_ms, limit),
            ).fetchall()
        return [
            {
                "symbol": symbol,
                "timestamp_ms": row["timestamp_ms"],
                "rate_per_hour": row["rate_per_hour"],
                "available": bool(row["available"]),
                "available_notional_usdt": row["available_notional_usdt"],
                "source": row["source"],
            }
            for row in rows
        ]

    def latest_as_of(self, symbol, *, as_of_timestamp_ms, max_age_ms):
        if not _valid_symbol(symbol):
            raise ValueError("symbol必须是规范化交易对")
        if not _timestamp(as_of_timestamp_ms):
            raise ValueError("as_of_timestamp_ms无效")
        if (
            isinstance(max_age_ms, bool)
            or not isinstance(max_age_ms, int)
            or not 0 <= max_age_ms <= 7 * 86_400_000
        ):
            raise ValueError("max_age_ms必须在0到7天之间")
        with activity_lease(
            self.activity_lock_database,
            task_id=f"borrow-rate-history:latest:{symbol}",
        ), self._connect() as db:
            row = db.execute(
                """SELECT timestamp_ms, rate_per_hour, available,
                          available_notional_usdt, source
                   FROM borrow_rate_snapshots
                   WHERE symbol=? AND timestamp_ms<=?
                   ORDER BY timestamp_ms DESC LIMIT 1""",
                (symbol, as_of_timestamp_ms),
            ).fetchone()
        if row is None or as_of_timestamp_ms - row["timestamp_ms"] > max_age_ms:
            return None
        return {
            "symbol": symbol,
            "timestamp_ms": row["timestamp_ms"],
            "rate_per_hour": row["rate_per_hour"],
            "available": bool(row["available"]),
            "available_notional_usdt": row["available_notional_usdt"],
            "source": row["source"],
            "age_ms": as_of_timestamp_ms - row["timestamp_ms"],
        }

    def coverage(self, symbol=None):
        if symbol is not None and not _valid_symbol(symbol):
            raise ValueError("symbol必须是规范化交易对")
        with activity_lease(
            self.activity_lock_database,
            task_id="borrow-rate-history:coverage",
        ), self._connect() as db:
            if symbol is None:
                rows = db.execute(
                    """SELECT symbol, COUNT(*) AS snapshots,
                              MIN(timestamp_ms) AS first_timestamp_ms,
                              MAX(timestamp_ms) AS last_timestamp_ms,
                              SUM(CASE WHEN available=1 THEN 1 ELSE 0 END) AS available_count
                       FROM borrow_rate_snapshots
                       GROUP BY symbol ORDER BY symbol"""
                ).fetchall()
            else:
                rows = db.execute(
                    """SELECT symbol, COUNT(*) AS snapshots,
                              MIN(timestamp_ms) AS first_timestamp_ms,
                              MAX(timestamp_ms) AS last_timestamp_ms,
                              SUM(CASE WHEN available=1 THEN 1 ELSE 0 END) AS available_count
                       FROM borrow_rate_snapshots WHERE symbol=?
                       GROUP BY symbol""",
                    (symbol,),
                ).fetchall()
        return [dict(row) for row in rows]


    def prune_before(self, cutoff_time_ms):
        """删除过期借币历史快照，保留两年窗口内的数据。"""
        if not _timestamp(cutoff_time_ms):
            raise ValueError("cutoff_time_ms必须是正的毫秒时间戳")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "DELETE FROM borrow_rate_snapshots WHERE timestamp_ms < ?",
                (cutoff_time_ms,),
            )
            deleted = cursor.rowcount
            db.commit()
        return {"deleted": deleted, "cutoff_time_ms": cutoff_time_ms}

    def verify_integrity(self, *, activity_guard=True):
        """以有界内存校验SQLite结构和借币历史内容哈希。"""
        errors = []
        row_count = 0
        guard = (
            activity_lease(
                self.activity_lock_database,
                task_id="borrow-rate-history:integrity",
            )
            if activity_guard else nullcontext()
        )
        with guard, self._connect() as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                errors.append(f"sqlite_integrity:{integrity}")
            cursor = db.execute(
                """SELECT symbol, timestamp_ms, rate_per_hour, available,
                          available_notional_usdt, source, payload_sha256
                   FROM borrow_rate_snapshots"""
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    row_count += 1
                    item = {
                        "symbol": row["symbol"],
                        "timestamp_ms": row["timestamp_ms"],
                        "rate_per_hour": row["rate_per_hour"],
                        "available": bool(row["available"]),
                        "available_notional_usdt": row["available_notional_usdt"],
                        "source": row["source"],
                    }
                    if _payload_hash(item) != row["payload_sha256"]:
                        errors.append(
                            f"checksum:{row['symbol']}/{row['timestamp_ms']}"
                        )
        return {
            "valid": not errors,
            "row_count": row_count,
            "errors": errors,
        }
