"""SQLite持久化告警审计日志；通知失败保留记录供复核和重试。"""
from __future__ import annotations
import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable


class AlertAuditError(RuntimeError):
    """告警审计配置、数据或存储操作无效。"""


class SQLiteAlertAuditLog:
    """将告警尝试持久化到本地SQLite；不连接交易所或执行交易。"""

    def __init__(self, path: str | Path, *, notifier: Callable[[dict], object] | None = None,
                 clock: Callable[[], float] = time.time, max_rows: int = 100_000) -> None:
        if not isinstance(path, (str, Path)) or not str(path).strip() or str(path) == ":memory:":
            raise AlertAuditError("path必须是有效的持久化文件路径")
        if notifier is not None and not callable(notifier):
            raise AlertAuditError("notifier必须可调用")
        if not callable(clock):
            raise AlertAuditError("clock必须可调用")
        if isinstance(max_rows, bool) or not isinstance(max_rows, int) or not 1 <= max_rows <= 1_000_000:
            raise AlertAuditError("max_rows必须在1到1000000之间")
        self._path = Path(path)
        self._notifier = notifier
        self._clock = clock
        self._max_rows = max_rows
        self._lock = threading.RLock()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        db = sqlite3.connect(str(self._path), timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _initialize(self):
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS alert_audit_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fingerprint TEXT NOT NULL, category TEXT NOT NULL, severity TEXT NOT NULL,
                symbol TEXT, message TEXT NOT NULL, payload_json TEXT NOT NULL,
                delivery_status TEXT NOT NULL CHECK(delivery_status IN ('recorded','delivered','failed')),
                delivery_error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_alert_audit_created ON alert_audit_events(created_at DESC, id DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_alert_audit_fingerprint ON alert_audit_events(fingerprint)")

    def __call__(self, event: dict) -> dict:
        if not isinstance(event, dict):
            raise AlertAuditError("event必须是对象")
        fingerprint = event.get("fingerprint")
        if not isinstance(fingerprint, str) or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None:
            raise AlertAuditError("fingerprint必须是64位小写SHA-256")
        category, severity, message, symbol = (
            event.get("category"), event.get("severity"), event.get("message"), event.get("symbol")
        )
        if not isinstance(category, str) or not category or len(category) > 64:
            raise AlertAuditError("category无效")
        if not isinstance(severity, str) or severity not in {"info", "warning", "critical"}:
            raise AlertAuditError("severity无效")
        if not isinstance(message, str) or not message or len(message) > 512:
            raise AlertAuditError("message无效")
        if symbol is not None and (
            not isinstance(symbol, str) or len(symbol) > 30 or not symbol.isalnum() or symbol != symbol.upper()
        ):
            raise AlertAuditError("symbol无效")
        try:
            payload_json = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError):
            raise AlertAuditError("event必须是有限JSON数据") from None
        if len(payload_json.encode("utf-8")) > 8192:
            raise AlertAuditError("event超过审计存储大小限制")
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise AlertAuditError("clock返回值无效")
        with self._lock, self._connect() as db:
            cursor = db.execute("""INSERT INTO alert_audit_events
                (fingerprint, category, severity, symbol, message, payload_json,
                 delivery_status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 'recorded', ?, ?)""",
                (fingerprint, category, severity, symbol, message, payload_json, now, now))
            event_id = cursor.lastrowid
            db.execute("""DELETE FROM alert_audit_events WHERE id IN (
                SELECT id FROM alert_audit_events ORDER BY id DESC LIMIT -1 OFFSET ?)""",
                (self._max_rows,))
        if self._notifier is None:
            return {"status": "recorded", "event_id": event_id}
        try:
            self._notifier(dict(event))
        except Exception as error:
            error_text = f"{type(error).__name__}: {error}"[:512]
            with self._lock, self._connect() as db:
                db.execute("""UPDATE alert_audit_events
                    SET delivery_status='failed', delivery_error=?, updated_at=? WHERE id=?""",
                    (error_text, float(self._clock()), event_id))
            raise
        with self._lock, self._connect() as db:
            db.execute("""UPDATE alert_audit_events
                SET delivery_status='delivered', delivery_error=NULL, updated_at=? WHERE id=?""",
                (float(self._clock()), event_id))
        return {"status": "delivered", "event_id": event_id}

    def list_events(self, *, limit: int = 100, category: str | None = None,
                    delivery_status: str | None = None) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise AlertAuditError("limit必须在1到1000之间")
        if category is not None and (
            not isinstance(category, str) or not category or len(category) > 64
        ):
            raise AlertAuditError("category无效")
        if delivery_status is not None and (not isinstance(delivery_status, str) or delivery_status not in {"recorded", "delivered", "failed"}):
            raise AlertAuditError("delivery_status无效")
        clauses, values = [], []
        if category is not None:
            clauses.append("category=?"); values.append(category)
        if delivery_status is not None:
            clauses.append("delivery_status=?"); values.append(delivery_status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._connect() as db:
            rows = db.execute("SELECT * FROM alert_audit_events" + where + " ORDER BY id DESC LIMIT ?",
                              (*values, limit)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item.pop("payload_json"))
            result.append(item)
        return result

    def retry_failed(self, event_id: int) -> dict:
        """显式重试一条失败告警；创建新的审计尝试，不覆盖原失败记录。"""
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if self._notifier is None:
            raise AlertAuditError("未配置notifier，不能重试外部通知")
        with self._connect() as db:
            row = db.execute(
                "SELECT payload_json, delivery_status FROM alert_audit_events WHERE id=?",
                (event_id,),
            ).fetchone()
        if row is None:
            raise AlertAuditError("审计事件不存在或已超出保留范围")
        if row["delivery_status"] != "failed":
            raise AlertAuditError("仅允许重试failed状态的审计事件")
        payload = json.loads(row["payload_json"])
        result = self(payload)
        return {
            "status": "retried",
            "original_event_id": event_id,
            "retry_event_id": result["event_id"],
            "delivery_status": result["status"],
        }

    def status(self) -> dict:
        with self._connect() as db:
            row = db.execute("""SELECT COUNT(*) AS total,
                SUM(CASE WHEN delivery_status='failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN delivery_status='delivered' THEN 1 ELSE 0 END) AS delivered
                FROM alert_audit_events""").fetchone()
        return {"total_events": int(row["total"] or 0), "failed_deliveries": int(row["failed"] or 0),
                "delivered": int(row["delivered"] or 0), "max_rows": self._max_rows}
