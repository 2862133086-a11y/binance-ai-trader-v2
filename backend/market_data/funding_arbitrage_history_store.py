"""资金费率套利历史数据 SQLite 存储。

保存实际资金费结算事件与当时可用的预测快照，供无前视偏差回测读取。
不生成预测、不提交订单、不保存账户密钥。
"""
import math
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading

from backend.security.sqlite_filesystem import assert_local_sqlite_filesystem


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _timestamp(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 < value <= 9_223_372_036_854_775_807
    )


def _symbol(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.strip().isalnum()
        and len(value.strip()) <= 30
    )


class FundingArbitrageHistoryStore:
    """本地 SQLite 历史资金费事件和预测快照存储。"""

    def __init__(
        self, database_path, *, timeout_seconds=5.0,
        shared_group_access=False,
    ):
        if isinstance(database_path, Path):
            database_path = str(database_path)
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("数据库路径必须是非空字符串")
        if not _finite(timeout_seconds) or timeout_seconds <= 0 or timeout_seconds > 60:
            raise ValueError("数据库超时必须在0到60秒之间")
        if not isinstance(shared_group_access, bool):
            raise ValueError("shared_group_access必须是布尔值")
        self.shared_group_access = shared_group_access
        self.database_path = (
            ":memory:" if database_path == ":memory:"
            else os.path.abspath(database_path)
        )
        if self.database_path != ":memory:":
            parent = os.path.dirname(self.database_path)
            os.makedirs(parent, exist_ok=True)
            assert_local_sqlite_filesystem(self.database_path)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.database_path,
            timeout=float(timeout_seconds),
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA synchronous=FULL")
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS funding_settlements (
                    symbol TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    funding_rate REAL NOT NULL,
                    mark_price REAL NOT NULL,
                    spot_price REAL NOT NULL,
                    spot_price_timestamp_ms INTEGER NOT NULL,
                    spot_price_source TEXT NOT NULL,
                    PRIMARY KEY (symbol, timestamp_ms)
                )
                """
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS funding_forecasts (
                    symbol TEXT NOT NULL,
                    forecast_timestamp_ms INTEGER NOT NULL,
                    target_funding_time_ms INTEGER NOT NULL,
                    predicted_funding_rate REAL NOT NULL,
                    source TEXT NOT NULL,
                    PRIMARY KEY (
                        symbol, forecast_timestamp_ms, target_funding_time_ms
                    )
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_funding_settlements_time "
                "ON funding_settlements(symbol, timestamp_ms)"
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_funding_forecasts_time "
                "ON funding_forecasts(symbol, forecast_timestamp_ms)"
            )
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS funding_opportunity_snapshots (
                    symbol TEXT NOT NULL,
                    evaluated_at_ms INTEGER NOT NULL,
                    target_funding_time_ms INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(symbol, evaluated_at_ms, target_funding_time_ms)
                )
                """
            )
            self._connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_funding_opportunities_time "
                "ON funding_opportunity_snapshots(symbol, evaluated_at_ms)"
            )
            if self.shared_group_access:
                self._ensure_shared_group_permissions()

    def _ensure_shared_group_permissions(self):
        """共享研究数据库时，确保SQLite主库/WAL/SHM对目录组可读写。"""
        if self.database_path == ":memory:":
            return
        for suffix in ("", "-wal", "-shm"):
            path = self.database_path + suffix
            if not os.path.exists(path):
                continue
            current_mode = stat.S_IMODE(os.stat(path).st_mode)
            if current_mode == 0o660:
                continue
            try:
                os.chmod(path, 0o660)
            except PermissionError:
                if current_mode & 0o060 == 0o060 and current_mode & 0o007 == 0:
                    continue
                raise RuntimeError(
                    "共享资金费研究数据库文件缺少组读写权限；"
                    "请停止服务并将数据库/WAL/SHM文件组设为binance-funding-research"
                ) from None

    def __enter__(self):
        with self._lock:
            self._require_open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def close(self):
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def _require_open(self):
        if self._connection is None:
            raise RuntimeError("历史数据存储已关闭")

    def record_settlement_events(self, symbol, events):
        """写入实际结算事件；重复且内容一致时幂等，冲突时拒绝。"""
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        symbol = symbol.strip().upper()
        if not isinstance(events, list) or not events:
            raise ValueError("结算事件必须是非空列表")

        normalized = []
        previous_timestamp = 0
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                raise ValueError(f"第{index}条结算事件格式无效")
            timestamp = event.get("timestamp_ms")
            rate = event.get("funding_rate")
            mark = event.get("mark_price")
            spot = event.get("spot_price")
            spot_timestamp = event.get("spot_price_timestamp_ms")
            source = event.get("spot_price_source")
            if not _timestamp(timestamp) or timestamp <= previous_timestamp:
                raise ValueError(f"第{index}条结算事件时间戳无效或未排序")
            if not _finite(rate) or abs(rate) > 0.05:
                raise ValueError(f"第{index}条实际资金费率无效")
            if not _finite(mark) or mark <= 0:
                raise ValueError(f"第{index}条永续标记价格无效")
            if not _finite(spot) or spot <= 0:
                raise ValueError(f"第{index}条现货价格无效")
            if (
                not _timestamp(spot_timestamp)
                or spot_timestamp >= timestamp
                or timestamp - spot_timestamp > 60_000
            ):
                raise ValueError(f"第{index}条现货价格时间必须早于结算且不超过60秒")

            if not isinstance(source, str) or not source.strip():
                raise ValueError(f"第{index}条现货价格来源缺失")
            normalized.append((
                symbol, timestamp, float(rate), float(mark), float(spot),
                spot_timestamp, source.strip(),
            ))
            previous_timestamp = timestamp

        with self._lock:
            self._require_open()
            connection = self._connection
            inserted = 0
            transaction_started = False
            try:
                connection.execute("BEGIN IMMEDIATE")
                transaction_started = True
                for row in normalized:
                    existing = connection.execute(
                        """
                        SELECT funding_rate, mark_price, spot_price,
                               spot_price_timestamp_ms, spot_price_source
                        FROM funding_settlements
                        WHERE symbol=? AND timestamp_ms=?
                        """,
                        (row[0], row[1]),
                    ).fetchone()
                    if existing is not None:
                        actual = (
                            existing["funding_rate"], existing["mark_price"],
                            existing["spot_price"], existing["spot_price_timestamp_ms"],
                            existing["spot_price_source"],
                        )
                        expected = (row[2], row[3], row[4], row[5], row[6])
                        if actual != expected:
                            raise ValueError("同一结算时间已存在冲突的历史事件")
                        continue
                    connection.execute(
                        """
                        INSERT INTO funding_settlements (
                            symbol, timestamp_ms, funding_rate, mark_price,
                            spot_price, spot_price_timestamp_ms, spot_price_source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        row,
                    )
                    inserted += 1
                connection.execute("COMMIT")
                transaction_started = False
                if self.shared_group_access:
                    self._ensure_shared_group_permissions()
            except Exception:
                if transaction_started:
                    connection.execute("ROLLBACK")
                raise
            return {"status": "stored", "inserted": inserted, "duplicates": len(normalized) - inserted}

    def record_forecast_snapshot(
        self,
        *,
        symbol,
        forecast_timestamp_ms,
        target_funding_time_ms,
        predicted_funding_rate,
        source,
    ):
        """保存当时可用的下一次结算预测快照。"""
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if (
            not _timestamp(forecast_timestamp_ms)
            or not _timestamp(target_funding_time_ms)
            or target_funding_time_ms <= forecast_timestamp_ms
        ):
            raise ValueError("预测时间和目标结算时间顺序无效")
        if not _finite(predicted_funding_rate) or abs(predicted_funding_rate) > 0.05:
            raise ValueError("预测资金费率无效")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("预测来源必须明确记录")
        symbol = symbol.strip().upper()
        values = (
            symbol, forecast_timestamp_ms, target_funding_time_ms,
            float(predicted_funding_rate), source.strip(),
        )
        with self._lock:
            self._require_open()
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                existing = connection.execute(
                    """
                    SELECT predicted_funding_rate, source
                    FROM funding_forecasts
                    WHERE symbol=? AND forecast_timestamp_ms=? AND target_funding_time_ms=?
                    """,
                    values[:3],
                ).fetchone()
                if existing is not None:
                    if (
                        existing["predicted_funding_rate"] != values[3]
                        or existing["source"] != values[4]
                    ):
                        raise ValueError("同一预测时间已存在冲突的预测快照")
                    connection.execute("COMMIT")
                    return {"status": "duplicate", "inserted": 0}
                connection.execute(
                    """
                    INSERT INTO funding_forecasts (
                        symbol, forecast_timestamp_ms, target_funding_time_ms,
                        predicted_funding_rate, source
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    values,
                )
                connection.execute("COMMIT")
                if self.shared_group_access:
                    self._ensure_shared_group_permissions()
                return {"status": "stored", "inserted": 1}
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    def latest_forecast_as_of(
        self,
        symbol,
        *,
        target_funding_time_ms,
        as_of_timestamp_ms,
        max_age_ms=None,
    ):
        """读取指定结算事件在给定时点之前最新可用的预测快照。

        仅返回 forecast_timestamp_ms <= as_of_timestamp_ms 且目标结算时间
        晚于 as_of 的记录，避免回测误取入场之后才生成的预测。
        """
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if (
            not _timestamp(target_funding_time_ms)
            or not _timestamp(as_of_timestamp_ms)
            or target_funding_time_ms <= as_of_timestamp_ms
        ):
            raise ValueError("预测查询时点必须早于目标结算时间")
        if max_age_ms is not None and (
            isinstance(max_age_ms, bool)
            or not isinstance(max_age_ms, int)
            or max_age_ms <= 0
        ):
            raise ValueError("预测最大数据年龄无效")
        minimum_forecast_time = (
            max(1, as_of_timestamp_ms - max_age_ms)
            if max_age_ms is not None else 1
        )
        with self._lock:
            self._require_open()
            row = self._connection.execute(
                """
                SELECT forecast_timestamp_ms, target_funding_time_ms,
                       predicted_funding_rate, source
                FROM funding_forecasts
                WHERE symbol=?
                  AND target_funding_time_ms=?
                  AND forecast_timestamp_ms<=?
                  AND forecast_timestamp_ms>=?
                ORDER BY forecast_timestamp_ms DESC
                LIMIT 1
                """,
                (
                    symbol.strip().upper(),
                    target_funding_time_ms,
                    as_of_timestamp_ms,
                    minimum_forecast_time,
                ),
            ).fetchone()
        if row is None:
            return None
        return {
            "symbol": symbol.strip().upper(),
            "forecast_timestamp_ms": row["forecast_timestamp_ms"],
            "target_funding_time_ms": row["target_funding_time_ms"],
            "predicted_funding_rate": row["predicted_funding_rate"],
            "source": row["source"],
        }

    def latest_settlement_event(self, symbol):
        """读取指定交易对最近一条实际结算事件，供增量归档续传使用。"""
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        normalized_symbol = symbol.strip().upper()
        with self._lock:
            self._require_open()
            row = self._connection.execute(
                """
                SELECT timestamp_ms, funding_rate, mark_price, spot_price,
                       spot_price_timestamp_ms, spot_price_source
                FROM funding_settlements
                WHERE symbol=?
                ORDER BY timestamp_ms DESC
                LIMIT 1
                """,
                (normalized_symbol,),
            ).fetchone()
        if row is None:
            return None
        return {
            "symbol": normalized_symbol,
            "timestamp_ms": row["timestamp_ms"],
            "funding_rate": row["funding_rate"],
            "mark_price": row["mark_price"],
            "spot_price": row["spot_price"],
            "spot_price_timestamp_ms": row["spot_price_timestamp_ms"],
            "spot_price_source": row["spot_price_source"],
        }

    def load_settlement_events(self, symbol, *, start_time_ms, end_time_ms):
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if (
            not _timestamp(start_time_ms)
            or not _timestamp(end_time_ms)
            or start_time_ms > end_time_ms
        ):
            raise ValueError("历史事件查询时间范围无效")
        with self._lock:
            self._require_open()
            rows = self._connection.execute(
                """
                SELECT timestamp_ms, funding_rate, mark_price, spot_price,
                       spot_price_timestamp_ms, spot_price_source
                FROM funding_settlements
                WHERE symbol=? AND timestamp_ms>=? AND timestamp_ms<=?
                ORDER BY timestamp_ms ASC
                """,
                (symbol.strip().upper(), start_time_ms, end_time_ms),
            ).fetchall()
        return [
            {
                "funding_event_id": (
                    f"binance:futures:funding:{symbol.strip().upper()}:{row['timestamp_ms']}"
                ),
                "timestamp_ms": row["timestamp_ms"],
                "funding_rate": row["funding_rate"],
                "mark_price": row["mark_price"],
                "spot_price": row["spot_price"],
                "spot_price_timestamp_ms": row["spot_price_timestamp_ms"],
                "spot_price_source": row["spot_price_source"],
            }
            for row in rows
        ]

    def load_forecast_snapshots(
        self,
        symbol,
        *,
        start_time_ms,
        end_time_ms,
        target_start_time_ms=None,
        target_end_time_ms=None,
    ):
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if (
            not _timestamp(start_time_ms)
            or not _timestamp(end_time_ms)
            or start_time_ms > end_time_ms
        ):
            raise ValueError("预测快照查询时间范围无效")
        if (target_start_time_ms is None) != (target_end_time_ms is None):
            raise ValueError("目标结算时间筛选必须同时提供开始和结束时间")
        if target_start_time_ms is not None and (
            not _timestamp(target_start_time_ms)
            or not _timestamp(target_end_time_ms)
            or target_start_time_ms > target_end_time_ms
        ):
            raise ValueError("预测目标结算时间范围无效")

        query = """
            SELECT forecast_timestamp_ms, target_funding_time_ms,
                   predicted_funding_rate, source
            FROM funding_forecasts
            WHERE symbol=? AND forecast_timestamp_ms>=? AND forecast_timestamp_ms<=?
        """
        params = [symbol.strip().upper(), start_time_ms, end_time_ms]
        if target_start_time_ms is not None:
            query += " AND target_funding_time_ms>=? AND target_funding_time_ms<=?"
            params.extend([target_start_time_ms, target_end_time_ms])
        query += " ORDER BY forecast_timestamp_ms ASC, target_funding_time_ms ASC"

        with self._lock:
            self._require_open()
            rows = self._connection.execute(query, tuple(params)).fetchall()
        return [
            {
                "symbol": symbol.strip().upper(),
                "forecast_timestamp_ms": row["forecast_timestamp_ms"],
                "target_funding_time_ms": row["target_funding_time_ms"],
                "predicted_funding_rate": row["predicted_funding_rate"],
                "source": row["source"],
            }
            for row in rows
        ]


    def record_opportunity_snapshot(
        self, *, symbol, evaluated_at_ms, target_funding_time_ms, payload,
    ):
        """持久化资金费套利研究扫描结果；相同主键内容冲突时拒绝覆盖。"""
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if not _timestamp(evaluated_at_ms) or not _timestamp(target_funding_time_ms):
            raise ValueError("机会评估时间或目标结算时间无效")
        if target_funding_time_ms <= evaluated_at_ms:
            raise ValueError("目标结算时间必须晚于评估时间")
        if not isinstance(payload, dict):
            raise ValueError("机会快照payload必须是对象")
        try:
            payload_json = json.dumps(
                payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError(f"机会快照无法规范化：{error}") from None
        symbol = symbol.strip().upper()
        with self._lock:
            self._require_open()
            existing = self._connection.execute(
                """SELECT payload_json FROM funding_opportunity_snapshots
                   WHERE symbol=? AND evaluated_at_ms=? AND target_funding_time_ms=?""",
                (symbol, evaluated_at_ms, target_funding_time_ms),
            ).fetchone()
            if existing is not None:
                if existing["payload_json"] != payload_json:
                    raise ValueError("同一评估时间和目标结算时间已存在冲突机会快照")
                return {"status": "stored", "inserted": 0, "duplicate": True}
            self._connection.execute(
                """INSERT INTO funding_opportunity_snapshots
                   (symbol, evaluated_at_ms, target_funding_time_ms, payload_json)
                   VALUES (?, ?, ?, ?)""",
                (symbol, evaluated_at_ms, target_funding_time_ms, payload_json),
            )
            if self.shared_group_access:
                self._ensure_shared_group_permissions()
        return {"status": "stored", "inserted": 1, "duplicate": False}

    def load_opportunity_snapshots(
        self, symbol, *, start_time_ms, end_time_ms, limit=500,
    ):
        if not _symbol(symbol):
            raise ValueError("交易对名称无效")
        if (
            not _timestamp(start_time_ms)
            or not _timestamp(end_time_ms)
            or start_time_ms > end_time_ms
        ):
            raise ValueError("机会快照查询时间范围无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit必须在1到5000之间")
        with self._lock:
            self._require_open()
            rows = self._connection.execute(
                """SELECT evaluated_at_ms, target_funding_time_ms, payload_json
                   FROM funding_opportunity_snapshots
                   WHERE symbol=? AND evaluated_at_ms>=? AND evaluated_at_ms<=?
                   ORDER BY evaluated_at_ms DESC LIMIT ?""",
                (symbol.strip().upper(), start_time_ms, end_time_ms, limit),
            ).fetchall()
        return [
            {
                "symbol": symbol.strip().upper(),
                "evaluated_at_ms": row["evaluated_at_ms"],
                "target_funding_time_ms": row["target_funding_time_ms"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]



    def verify_integrity(self):
        """检查SQLite结构及资金费历史记录的字段/JSON完整性。"""
        errors = []
        checked = {
            "settlements": 0,
            "forecasts": 0,
            "opportunities": 0,
        }
        with self._lock:
            self._require_open()
            connection = self._connection
            integrity_rows = connection.execute("PRAGMA integrity_check").fetchall()
            if not integrity_rows or any(row[0] != "ok" for row in integrity_rows):
                errors.append("sqlite_integrity_check_failed")

            cursor = connection.execute(
                """SELECT symbol, timestamp_ms, funding_rate, mark_price,
                          spot_price, spot_price_timestamp_ms, spot_price_source
                   FROM funding_settlements"""
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    checked["settlements"] += 1
                    if (
                        not _symbol(row["symbol"])
                        or not _timestamp(row["timestamp_ms"])
                        or not _finite(row["funding_rate"])
                        or abs(row["funding_rate"]) > 0.05
                        or not _finite(row["mark_price"])
                        or row["mark_price"] <= 0
                        or not _finite(row["spot_price"])
                        or row["spot_price"] <= 0
                        or not _timestamp(row["spot_price_timestamp_ms"])
                        or row["spot_price_timestamp_ms"] >= row["timestamp_ms"]
                        or row["timestamp_ms"] - row["spot_price_timestamp_ms"] > 60_000
                        or not isinstance(row["spot_price_source"], str)
                        or not row["spot_price_source"].strip()
                    ):
                        errors.append(
                            f"invalid_settlement:{row['symbol']}/{row['timestamp_ms']}"
                        )

            cursor = connection.execute(
                """SELECT symbol, forecast_timestamp_ms, target_funding_time_ms,
                          predicted_funding_rate, source
                   FROM funding_forecasts"""
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    checked["forecasts"] += 1
                    if (
                        not _symbol(row["symbol"])
                        or not _timestamp(row["forecast_timestamp_ms"])
                        or not _timestamp(row["target_funding_time_ms"])
                        or row["target_funding_time_ms"] <= row["forecast_timestamp_ms"]
                        or not _finite(row["predicted_funding_rate"])
                        or abs(row["predicted_funding_rate"]) > 0.05
                        or not isinstance(row["source"], str)
                        or not row["source"].strip()
                    ):
                        errors.append(
                            f"invalid_forecast:{row['symbol']}/{row['forecast_timestamp_ms']}"
                        )

            cursor = connection.execute(
                """SELECT symbol, evaluated_at_ms, target_funding_time_ms,
                          payload_json
                   FROM funding_opportunity_snapshots"""
            )
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for row in rows:
                    checked["opportunities"] += 1
                    try:
                        payload = json.loads(
                            row["payload_json"],
                            parse_constant=lambda value: (_ for _ in ()).throw(
                                ValueError(f"非法JSON常量：{value}")
                            ),
                        )
                    except (TypeError, ValueError, json.JSONDecodeError):
                        payload = None
                    if (
                        not _symbol(row["symbol"])
                        or not _timestamp(row["evaluated_at_ms"])
                        or not _timestamp(row["target_funding_time_ms"])
                        or row["target_funding_time_ms"] <= row["evaluated_at_ms"]
                        or not isinstance(payload, dict)
                    ):
                        errors.append(
                            f"invalid_opportunity:{row['symbol']}/{row['evaluated_at_ms']}"
                        )

        return {
            "valid": not errors,
            "checked": checked,
            "errors": errors,
        }

    def prune_before(self, cutoff_time_ms):
        """清理两年前的行情研究事件/预测快照，不删除交易账本或审批审计。"""
        if not _timestamp(cutoff_time_ms):
            raise ValueError("cutoff_time_ms必须是正的毫秒时间戳")
        with self._lock:
            self._require_open()
            connection = self._connection
            connection.execute("BEGIN IMMEDIATE")
            try:
                settlements = connection.execute(
                    "DELETE FROM funding_settlements WHERE timestamp_ms < ?",
                    (cutoff_time_ms,),
                ).rowcount
                forecasts = connection.execute(
                    "DELETE FROM funding_forecasts WHERE forecast_timestamp_ms < ?",
                    (cutoff_time_ms,),
                ).rowcount
                opportunities = connection.execute(
                    "DELETE FROM funding_opportunity_snapshots WHERE evaluated_at_ms < ?",
                    (cutoff_time_ms,),
                ).rowcount
                connection.execute("COMMIT")
                if self.shared_group_access:
                    self._ensure_shared_group_permissions()
            except Exception:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
        return {
            "cutoff_time_ms": cutoff_time_ms,
            "deleted_settlements": settlements,
            "deleted_forecasts": forecasts,
            "deleted_opportunity_snapshots": opportunities,
        }

    def load_all_opportunity_snapshots(
        self, *, start_time_ms, end_time_ms, limit=500,
    ):
        if (
            not _timestamp(start_time_ms)
            or not _timestamp(end_time_ms)
            or start_time_ms > end_time_ms
        ):
            raise ValueError("机会快照查询时间范围无效")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit必须在1到5000之间")
        with self._lock:
            self._require_open()
            rows = self._connection.execute(
                """SELECT symbol, evaluated_at_ms, target_funding_time_ms,
                          payload_json
                   FROM funding_opportunity_snapshots
                   WHERE evaluated_at_ms>=? AND evaluated_at_ms<=?
                   ORDER BY evaluated_at_ms DESC, symbol LIMIT ?""",
                (start_time_ms, end_time_ms, limit),
            ).fetchall()
        return [
            {
                "symbol": row["symbol"],
                "evaluated_at_ms": row["evaluated_at_ms"],
                "target_funding_time_ms": row["target_funding_time_ms"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]
