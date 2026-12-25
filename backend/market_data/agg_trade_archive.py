"""公开 USD-M aggTrade 长期 SQLite 归档；保留 ID 跳号证据，不伪造连续性。"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import shutil
from contextlib import contextmanager
from pathlib import Path

from backend.trading.agg_trade_queue_replay import validate_agg_trade_batch

_MAX_BATCH = 10_000


class AggTradeArchiveStore:
    """按交易对和聚合成交ID幂等保存公开成交事件。"""

    def __init__(
        self, database_path="data/agg_trade_history.sqlite3", *,
        min_free_bytes=512 * 1024 * 1024,
    ):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        if (
            isinstance(min_free_bytes, bool) or not isinstance(min_free_bytes, int)
            or min_free_bytes < 0
        ):
            raise ValueError("min_free_bytes必须是非负整数")
        self.database_path = str(Path(database_path).expanduser())
        self.min_free_bytes = min_free_bytes
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS archived_agg_trades (
                    symbol TEXT NOT NULL,
                    trade_id INTEGER NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL,
                    archived_at REAL NOT NULL,
                    gap_before INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(symbol, trade_id)
                );
                CREATE INDEX IF NOT EXISTS idx_archived_agg_trades_time
                    ON archived_agg_trades(symbol, timestamp_ms, trade_id);
                CREATE TABLE IF NOT EXISTS agg_trade_archive_files (
                    symbol TEXT NOT NULL,
                    source_file TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    first_trade_id INTEGER,
                    last_trade_id INTEGER,
                    archived_at REAL NOT NULL,
                    PRIMARY KEY(symbol, source_file)
                );
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _raw_event(item):
        return {
            "s": item["symbol"], "a": item["trade_id"],
            "T": item["timestamp_ms"], "p": str(item["price"]),
            "q": str(item["quantity"]), "m": item["buyer_is_maker"],
        }

    def latest_trade_id(self, symbol):
        if not isinstance(symbol, str) or not symbol.strip().isalnum():
            raise ValueError("symbol无效")
        with self._connect() as db:
            row = db.execute(
                "SELECT MAX(trade_id) AS latest FROM archived_agg_trades WHERE symbol=?",
                (symbol.strip().upper(),),
            ).fetchone()
        return row["latest"] if row and row["latest"] is not None else None

    def append_events(self, events, *, expected_symbol=None, source="binance_public_aggTrade"):
        if not isinstance(events, (list, tuple)) or not 1 <= len(events) <= _MAX_BATCH:
            raise ValueError("events必须是1到10000条的非空列表")
        if not isinstance(source, str) or not source.strip() or len(source) > 128:
            raise ValueError("source无效")
        free_bytes = shutil.disk_usage(Path(self.database_path).parent).free
        if free_bytes < self.min_free_bytes:
            raise OSError(
                f"历史成交数据库磁盘空间不足：剩余{free_bytes}字节，"
                f"最低保留{self.min_free_bytes}字节"
            )
        batch = validate_agg_trade_batch(events, expected_symbol=expected_symbol)
        symbol = batch[0]["symbol"]
        now = time.time()
        prepared = []
        for item in batch:
            payload = json.dumps({
                "symbol": item["symbol"], "trade_id": item["trade_id"],
                "timestamp_ms": item["timestamp_ms"], "price": str(item["price"]),
                "quantity": str(item["quantity"]),
                "buyer_is_maker": item["buyer_is_maker"],
            }, sort_keys=True, separators=(",", ":"), allow_nan=False)
            prepared.append((
                item["trade_id"], item["timestamp_ms"], payload,
                hashlib.sha256(payload.encode("utf-8")).hexdigest(),
            ))

        inserted = duplicates = gaps_resolved = 0
        unresolved_gap_predecessors = {}
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                """SELECT MAX(trade_id) AS latest FROM archived_agg_trades
                   WHERE symbol=? AND trade_id<?""",
                (symbol, prepared[0][0]),
            ).fetchone()["latest"]
            for trade_id, timestamp_ms, payload, digest in prepared:
                existing = db.execute(
                    "SELECT payload_sha256 FROM archived_agg_trades WHERE symbol=? AND trade_id=?",
                    (symbol, trade_id),
                ).fetchone()
                if existing is not None:
                    if existing["payload_sha256"] != digest:
                        raise ValueError(f"历史聚合成交内容冲突：{symbol}/{trade_id}")
                    duplicates += 1
                    if previous is None or trade_id > previous:
                        previous = trade_id
                    continue
                gap_before = int(previous is not None and trade_id > previous + 1)
                if gap_before:
                    unresolved_gap_predecessors[trade_id] = previous
                db.execute(
                    """INSERT INTO archived_agg_trades
                       (symbol, trade_id, timestamp_ms, payload_json,
                        payload_sha256, source, archived_at, gap_before)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (symbol, trade_id, timestamp_ms, payload, digest, source, now, gap_before),
                )
                inserted += 1
                following = db.execute(
                    """SELECT trade_id, gap_before FROM archived_agg_trades
                       WHERE symbol=? AND trade_id>? ORDER BY trade_id LIMIT 1""",
                    (symbol, trade_id),
                ).fetchone()
                if following is not None:
                    should_mark_gap = int(following["trade_id"] > trade_id + 1)
                    if should_mark_gap:
                        unresolved_gap_predecessors[following["trade_id"]] = trade_id
                        if not following["gap_before"]:
                            db.execute(
                                """UPDATE archived_agg_trades SET gap_before=1
                                   WHERE symbol=? AND trade_id=?""",
                                (symbol, following["trade_id"]),
                            )
                    elif following["gap_before"]:
                        db.execute(
                            """UPDATE archived_agg_trades SET gap_before=0
                               WHERE symbol=? AND trade_id=?""",
                            (symbol, following["trade_id"]),
                        )
                        unresolved_gap_predecessors.pop(following["trade_id"], None)
                        gaps_resolved += 1
                if previous is None or trade_id > previous:
                    previous = trade_id
            db.commit()
        gap_ranges = [
            [predecessor, gap_id]
            for gap_id, predecessor in sorted(unresolved_gap_predecessors.items())[:100]
        ]
        gaps = len(unresolved_gap_predecessors)
        return {
            "status": "success", "symbol": symbol, "inserted": inserted,
            "duplicates": duplicates, "id_gap_count": gaps,
            "gaps_resolved": gaps_resolved,
            "id_gap_ranges": gap_ranges,
            "id_sequence_contiguous": gaps == 0,
            "first_trade_id": batch[0]["trade_id"],
            "last_trade_id": batch[-1]["trade_id"],
            "latest_trade_id": self.latest_trade_id(symbol),
        }

    def query_events(self, symbol, *, start_time_ms=None, end_time_ms=None, limit=10_000):
        if not isinstance(symbol, str) or not symbol.strip().isalnum():
            raise ValueError("symbol无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_BATCH:
            raise ValueError("limit必须在1到10000之间")
        for name, value in (("start_time_ms", start_time_ms), ("end_time_ms", end_time_ms)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name}必须是非负毫秒整数")
        if start_time_ms is not None and end_time_ms is not None and start_time_ms > end_time_ms:
            raise ValueError("start_time_ms不能晚于end_time_ms")
        clauses = ["symbol=?"]
        params = [symbol.strip().upper()]
        if start_time_ms is not None:
            clauses.append("timestamp_ms>=?")
            params.append(start_time_ms)
        if end_time_ms is not None:
            clauses.append("timestamp_ms<=?")
            params.append(end_time_ms)
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT payload_json, gap_before FROM archived_agg_trades
                    WHERE {' AND '.join(clauses)}
                    ORDER BY trade_id LIMIT ?""", params,
            ).fetchall()
        return [
            {**json.loads(row["payload_json"]), "gap_before": bool(row["gap_before"])}
            for row in rows
        ]


    def record_source_file(
        self, symbol, source_file, source_sha256, row_count, *,
        first_trade_id=None, last_trade_id=None, archived_at=None,
    ):
        """记录已完整导入的官方归档文件；同名不同哈希拒绝覆盖。"""
        if not isinstance(symbol, str) or not symbol.strip().isalnum():
            raise ValueError("symbol无效")
        symbol = symbol.strip().upper()
        if (
            not isinstance(source_file, str) or not source_file
            or source_file != source_file.strip()
            or "/" in source_file or chr(92) in source_file
            or len(source_file) > 255
        ):
            raise ValueError("source_file必须是安全文件名")
        if (
            not isinstance(source_sha256, str) or len(source_sha256) != 64
            or any(char not in "0123456789abcdef" for char in source_sha256.lower())
        ):
            raise ValueError("source_sha256必须是64位十六进制SHA-256")
        if isinstance(row_count, bool) or not isinstance(row_count, int) or row_count < 0:
            raise ValueError("row_count必须是非负整数")
        for name, value in (("first_trade_id", first_trade_id), ("last_trade_id", last_trade_id)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name}必须是非负整数或None")
        if (first_trade_id is None) != (last_trade_id is None):
            raise ValueError("首尾成交ID必须同时提供或同时为空")
        if first_trade_id is not None and (
            first_trade_id > last_trade_id or row_count == 0
        ):
            raise ValueError("归档文件成交ID范围无效")
        if row_count > 0 and first_trade_id is None:
            raise ValueError("非空归档文件必须提供首尾成交ID")
        if archived_at is None:
            archived_at = time.time()
        if (
            isinstance(archived_at, bool) or not isinstance(archived_at, (int, float))
            or not 0 <= float(archived_at) < float("inf")
        ):
            raise ValueError("archived_at无效")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT source_sha256, row_count, first_trade_id, last_trade_id
                   FROM agg_trade_archive_files WHERE symbol=? AND source_file=?""",
                (symbol, source_file),
            ).fetchone()
            expected = (source_sha256.lower(), row_count, first_trade_id, last_trade_id)
            if existing is not None:
                actual = (
                    existing["source_sha256"], existing["row_count"],
                    existing["first_trade_id"], existing["last_trade_id"],
                )
                if actual != expected:
                    raise ValueError("同名历史归档文件的SHA-256或元数据冲突")
                db.commit()
                return {"status": "duplicate", "symbol": symbol, "source_file": source_file}
            db.execute(
                """INSERT INTO agg_trade_archive_files
                   (symbol, source_file, source_sha256, row_count,
                    first_trade_id, last_trade_id, archived_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (symbol, source_file, source_sha256.lower(), row_count,
                 first_trade_id, last_trade_id, float(archived_at)),
            )
            db.commit()
        return {"status": "recorded", "symbol": symbol, "source_file": source_file}

    def source_files(self, symbol):
        if not isinstance(symbol, str) or not symbol.strip().isalnum():
            raise ValueError("symbol无效")
        with self._connect() as db:
            rows = db.execute(
                """SELECT source_file, source_sha256, row_count,
                          first_trade_id, last_trade_id, archived_at
                   FROM agg_trade_archive_files WHERE symbol=?
                   ORDER BY source_file""",
                (symbol.strip().upper(),),
            ).fetchall()
        return [dict(row) for row in rows]


    def prune_before(self, cutoff_time_ms):
        """删除过期公开成交；保留官方来源文件清单作为不可变导入证据。"""
        if isinstance(cutoff_time_ms, bool) or not isinstance(cutoff_time_ms, int) or cutoff_time_ms <= 0:
            raise ValueError("cutoff_time_ms必须是正的毫秒时间戳")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            symbols = [
                row["symbol"] for row in db.execute(
                    "SELECT DISTINCT symbol FROM archived_agg_trades WHERE timestamp_ms < ?",
                    (cutoff_time_ms,),
                ).fetchall()
            ]
            cursor = db.execute(
                "DELETE FROM archived_agg_trades WHERE timestamp_ms < ?",
                (cutoff_time_ms,),
            )
            deleted = cursor.rowcount
            for symbol in symbols:
                first = db.execute(
                    """SELECT trade_id FROM archived_agg_trades
                       WHERE symbol=? ORDER BY trade_id LIMIT 1""",
                    (symbol,),
                ).fetchone()
                if first is not None:
                    db.execute(
                        """UPDATE archived_agg_trades SET gap_before=0
                           WHERE symbol=? AND trade_id=?""",
                        (symbol, first["trade_id"]),
                    )
            db.commit()
        return {
            "deleted": deleted, "cutoff_time_ms": cutoff_time_ms,
            "source_manifests_retained": True,
        }

    def verify_integrity(self):
        checked = 0
        with self._connect() as db:
            quick_check = db.execute("PRAGMA quick_check").fetchone()
            if quick_check is None or quick_check[0] != "ok":
                return {
                    "valid": False, "checked": 0,
                    "reason": "SQLite quick_check未通过",
                }
            cursor = db.execute(
                "SELECT symbol, trade_id, payload_json, payload_sha256 FROM archived_agg_trades"
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    digest = hashlib.sha256(row["payload_json"].encode("utf-8")).hexdigest()
                    if digest != row["payload_sha256"]:
                        return {"valid": False, "checked": checked, "reason": "SHA-256不匹配"}
                    payload = json.loads(row["payload_json"])
                    if payload.get("symbol") != row["symbol"] or payload.get("trade_id") != row["trade_id"]:
                        return {"valid": False, "checked": checked, "reason": "主键与内容不一致"}
                    checked += 1
        return {"valid": True, "checked": checked}
