"""现货/USDT永续历史K线SQLite归档。

归档按交易对、市场、周期和开盘时间唯一定位；重复数据幂等，
同一键出现不同内容时拒绝整批写入，避免静默覆盖历史。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from backend.market_data.kline_integrity_checker import KlineIntegrityChecker
from backend.market_data.data_validator import validate_kline


_MARKETS = {"spot", "futures"}
_MAX_BATCH = 100_000


def _validate_kline_batch(interval, klines, current_time_ms):
    if interval != "1M":
        result = KlineIntegrityChecker(interval).check(
            klines, current_time=current_time_ms,
        )
        if not result.get("valid"):
            raise ValueError(
                "归档K线不连续或未通过完整性检查："
                + "；".join(result.get("errors", []))
            )
        return

    previous_next_open = None
    for index, candle in enumerate(klines):
        if not isinstance(candle, dict) or not validate_kline(candle):
            raise ValueError(f"第{index + 1}根月K线OHLCV无效")
        open_time = candle.get("open_time")
        close_time = candle.get("close_time")
        if (
            isinstance(open_time, bool) or not isinstance(open_time, int)
            or isinstance(close_time, bool) or not isinstance(close_time, int)
            or open_time < 0 or close_time < open_time
        ):
            raise ValueError(f"第{index + 1}根月K线时间戳无效")
        current = datetime.fromtimestamp(open_time / 1000, tz=timezone.utc)
        if (
            current.day != 1 or current.hour != 0 or current.minute != 0
            or current.second != 0 or current.microsecond != 0
        ):
            raise ValueError(f"第{index + 1}根月K线开盘时间未对齐自然月")
        if current.month == 12:
            next_month = datetime(
                current.year + 1, 1, 1, tzinfo=timezone.utc,
            )
        else:
            next_month = datetime(
                current.year, current.month + 1, 1,
                tzinfo=timezone.utc,
            )
        expected_close = int(next_month.timestamp() * 1000) - 1
        if close_time != expected_close or close_time > current_time_ms:
            raise ValueError(f"第{index + 1}根月K线收盘时间无效或尚未收盘")
        if previous_next_open is not None and open_time != previous_next_open:
            raise ValueError("月K线序列存在重复、倒退或缺失月份")
        previous_next_open = int(next_month.timestamp() * 1000)


def _canonical_candle(candle):
    if not isinstance(candle, dict) or not validate_kline(candle):
        raise ValueError("K线OHLCV结构无效")
    open_time = candle.get("open_time")
    close_time = candle.get("close_time")
    if (
        isinstance(open_time, bool) or not isinstance(open_time, int)
        or isinstance(close_time, bool) or not isinstance(close_time, int)
        or open_time < 0 or close_time < open_time
    ):
        raise ValueError("K线时间戳无效")
    try:
        payload = json.dumps(
            candle, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"K线无法规范化：{error}") from None
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return open_time, close_time, payload, digest


class KlineArchiveStore:
    """历史K线归档存储。"""

    def __init__(self, database_path="data/market_history.sqlite3"):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path不能为空")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS archived_klines (
                    market TEXT NOT NULL CHECK(market IN ('spot', 'futures')),
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    open_time INTEGER NOT NULL,
                    close_time INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    payload_sha256 TEXT NOT NULL,
                    source TEXT NOT NULL,
                    archived_at REAL NOT NULL,
                    PRIMARY KEY(market, symbol, interval, open_time)
                );
                CREATE INDEX IF NOT EXISTS idx_archived_klines_range
                    ON archived_klines(market, symbol, interval, open_time);
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(
            self.database_path, timeout=5.0, isolation_level=None,
        )
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _validate_identity(market, symbol, interval):
        if market not in _MARKETS:
            raise ValueError("market必须是spot或futures")
        if (
            not isinstance(symbol, str) or not symbol
            or symbol != symbol.strip().upper()
            or not symbol.isalnum() or len(symbol) > 30
        ):
            raise ValueError("symbol必须是规范化交易对")
        if not isinstance(interval, str):
            raise ValueError("interval无效")
        if interval != "1M":
            KlineIntegrityChecker(interval)
        return market, symbol, interval

    def append_klines(
        self, market, symbol, interval, klines, *,
        source="binance_public", archived_at=None,
    ):
        market, symbol, interval = self._validate_identity(
            market, symbol, interval,
        )
        if not isinstance(klines, list) or not klines or len(klines) > _MAX_BATCH:
            raise ValueError("klines必须是1到100000根K线的列表")
        if (
            not isinstance(source, str) or not source.strip()
            or len(source) > 128
        ):
            raise ValueError("source无效")
        if archived_at is None:
            archived_at = time.time()
        if (
            isinstance(archived_at, bool)
            or not isinstance(archived_at, (int, float))
            or not 0 <= float(archived_at) < float("inf")
        ):
            raise ValueError("archived_at无效")

        normalized = [_canonical_candle(item) for item in klines]
        now_ms = int(float(archived_at) * 1000)
        _validate_kline_batch(interval, klines, now_ms)

        inserted = 0
        duplicates = 0
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for open_time, close_time, payload, digest in normalized:
                existing = db.execute(
                    """SELECT payload_sha256 FROM archived_klines
                       WHERE market=? AND symbol=? AND interval=? AND open_time=?""",
                    (market, symbol, interval, open_time),
                ).fetchone()
                if existing is not None:
                    if existing["payload_sha256"] != digest:
                        raise ValueError(
                            f"历史K线内容冲突：{market}/{symbol}/{interval}/{open_time}"
                        )
                    duplicates += 1
                    continue
                db.execute(
                    """INSERT INTO archived_klines
                       (market, symbol, interval, open_time, close_time,
                        payload_json, payload_sha256, source, archived_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        market, symbol, interval, open_time, close_time,
                        payload, digest, source, float(archived_at),
                    ),
                )
                inserted += 1
            db.commit()
        return {
            "status": "success",
            "market": market,
            "symbol": symbol,
            "interval": interval,
            "inserted": inserted,
            "duplicates": duplicates,
            "total": inserted + duplicates,
        }

    def query_klines(
        self, market, symbol, interval, *,
        start_time_ms=None, end_time_ms=None, limit=10_000,
    ):
        market, symbol, interval = self._validate_identity(
            market, symbol, interval,
        )
        if (
            isinstance(limit, bool) or not isinstance(limit, int)
            or not 1 <= limit <= _MAX_BATCH
        ):
            raise ValueError("limit必须是1到100000之间的整数")
        for name, value in (
            ("start_time_ms", start_time_ms),
            ("end_time_ms", end_time_ms),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name}必须是非负毫秒整数")
        if (
            start_time_ms is not None and end_time_ms is not None
            and start_time_ms > end_time_ms
        ):
            raise ValueError("start_time_ms不能晚于end_time_ms")

        clauses = ["market=?", "symbol=?", "interval=?"]
        params = [market, symbol, interval]
        if start_time_ms is not None:
            clauses.append("open_time>=?")
            params.append(start_time_ms)
        if end_time_ms is not None:
            clauses.append("open_time<=?")
            params.append(end_time_ms)
        params.append(limit)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT payload_json FROM archived_klines
                    WHERE {' AND '.join(clauses)}
                    ORDER BY open_time LIMIT ?""",
                params,
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def coverage(self, market=None, symbol=None, interval=None):
        clauses = []
        params = []
        for name, value in (
            ("market", market), ("symbol", symbol), ("interval", interval),
        ):
            if value is not None:
                clauses.append(f"{name}=?")
                params.append(value)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT market, symbol, interval, COUNT(*) AS candles,
                           MIN(open_time) AS first_open_time,
                           MAX(open_time) AS last_open_time,
                           MAX(close_time) AS last_close_time
                    FROM archived_klines{where}
                    GROUP BY market, symbol, interval
                    ORDER BY market, symbol, interval""",
                params,
            ).fetchall()
        return [dict(row) for row in rows]

    def find_gaps(self, market, symbol, interval, *, start_time_ms=None,
                  end_time_ms=None, max_gaps=10_000):
        market, symbol, interval = self._validate_identity(
            market, symbol, interval,
        )
        if (
            isinstance(max_gaps, bool) or not isinstance(max_gaps, int)
            or not 1 <= max_gaps <= 100_000
        ):
            raise ValueError("max_gaps必须是1到100000之间的整数")
        for name, value in (("start_time_ms", start_time_ms), ("end_time_ms", end_time_ms)):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a nonnegative millisecond timestamp")
        if start_time_ms is not None and end_time_ms is not None and start_time_ms > end_time_ms:
            raise ValueError("start_time_ms cannot be after end_time_ms")
        clauses = ["market=?", "symbol=?", "interval=?"]
        params = [market, symbol, interval]
        if start_time_ms is not None:
            clauses.append("open_time>=?")
            params.append(start_time_ms)
        if end_time_ms is not None:
            clauses.append("open_time<=?")
            params.append(end_time_ms)
        with self._connect() as db:
            rows = db.execute(
                f"""SELECT open_time FROM archived_klines
                    WHERE {' AND '.join(clauses)}
                    ORDER BY open_time""",
                params,
            ).fetchall()
        timestamps = [row["open_time"] for row in rows]
        if interval == "1M":
            def next_open(value):
                current = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
                if current.month == 12:
                    nxt = datetime(current.year + 1, 1, 1, tzinfo=timezone.utc)
                else:
                    nxt = datetime(current.year, current.month + 1, 1, tzinfo=timezone.utc)
                return int(nxt.timestamp() * 1000)
        else:
            step = KlineIntegrityChecker(interval).interval_ms
            def next_open(value):
                return value + step

        gaps = []
        for previous, current in zip(timestamps, timestamps[1:]):
            expected = next_open(previous)
            while expected < current:
                gaps.append(expected)
                if len(gaps) >= max_gaps:
                    return gaps
                next_expected = next_open(expected)
                if next_expected <= expected:
                    raise ValueError("K线周期推进计算无效")
                expected = next_expected
        return gaps


    def prune_before(self, cutoff_time_ms):
        """删除指定时间之前的行情K线；调用方必须先确认无活动回测引用。"""
        if isinstance(cutoff_time_ms, bool) or not isinstance(cutoff_time_ms, int) or cutoff_time_ms <= 0:
            raise ValueError("cutoff_time_ms必须是正的毫秒时间戳")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "DELETE FROM archived_klines WHERE open_time < ?",
                (cutoff_time_ms,),
            )
            deleted = cursor.rowcount
            db.commit()
        return {"deleted": deleted, "cutoff_time_ms": cutoff_time_ms}

    def verify_integrity(self):
        """以有界内存校验SQLite结构和K线内容哈希。"""
        errors = []
        row_count = 0
        with self._connect() as db:
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                errors.append(f"sqlite_integrity:{integrity}")
            cursor = db.execute(
                """SELECT market, symbol, interval, open_time,
                          payload_json, payload_sha256
                   FROM archived_klines"""
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    row_count += 1
                    digest = hashlib.sha256(
                        row["payload_json"].encode("utf-8")
                    ).hexdigest()
                    if digest != row["payload_sha256"]:
                        errors.append(
                            f"checksum:{row['market']}/{row['symbol']}/"
                            f"{row['interval']}/{row['open_time']}"
                        )
        return {
            "valid": not errors,
            "row_count": row_count,
            "errors": errors,
        }
