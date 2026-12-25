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
        db.execute("PRAGMA foreign_keys=ON")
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
            db.execute("""CREATE TABLE IF NOT EXISTS alert_audit_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL REFERENCES alert_audit_events(id) ON DELETE CASCADE,
                action TEXT NOT NULL CHECK(action IN ('acknowledged', 'resolved')),
                actor TEXT NOT NULL,
                note TEXT NOT NULL,
                created_at REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_alert_audit_reviews_event ON alert_audit_reviews(event_id, id DESC)")
            db.execute("""CREATE TABLE IF NOT EXISTS alert_audit_retries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL REFERENCES alert_audit_events(id) ON DELETE CASCADE,
                retry_event_id INTEGER REFERENCES alert_audit_events(id) ON DELETE SET NULL,
                actor TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('delivered', 'failed')),
                created_at REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_alert_audit_retries_event ON alert_audit_retries(event_id, id DESC)")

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
            clauses.append("category=?")
            values.append(category)
        if delivery_status is not None:
            clauses.append("delivery_status=?")
            values.append(delivery_status)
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

    def retry_failed(self, event_id: int, *, actor: str | None = None) -> dict:
        """显式重试一条失败告警；创建新的审计尝试，不覆盖原失败记录。"""
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if actor is not None and (
            not isinstance(actor, str)
            or re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", actor) is None
        ):
            raise AlertAuditError("actor必须是1到64位安全标识")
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
        retry_event_id = None
        status = "failed"
        try:
            result = self(payload)
            retry_event_id = result["event_id"]
            status = "delivered" if result["status"] == "delivered" else "failed"
            if status != "delivered":
                raise AlertAuditError("重试未完成外部通知投递")
        except Exception:
            if actor is not None:
                with self._connect() as db:
                    db.execute(
                        "INSERT INTO alert_audit_retries "
                        "(event_id, retry_event_id, actor, status, created_at) "
                        "VALUES (?, ?, ?, 'failed', ?)",
                        (event_id, retry_event_id, actor, float(self._clock())),
                    )
            raise
        if actor is not None:
            with self._connect() as db:
                db.execute(
                    "INSERT INTO alert_audit_retries "
                    "(event_id, retry_event_id, actor, status, created_at) "
                    "VALUES (?, ?, ?, 'delivered', ?)",
                    (event_id, retry_event_id, actor, float(self._clock())),
                )
        return {
            "status": "retried",
            "original_event_id": event_id,
            "retry_event_id": retry_event_id,
            "delivery_status": result["status"],
            "actor": actor,
        }

    def list_retry_operations(self, event_id: int, *, limit: int = 100) -> list[dict]:
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise AlertAuditError("limit必须在1到1000之间")
        with self._connect() as db:
            rows = db.execute(
                "SELECT id, event_id, retry_event_id, actor, status, created_at "
                "FROM alert_audit_retries WHERE event_id=? ORDER BY id DESC LIMIT ?",
                (event_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def _record_review(self, event_id: int, action: str, actor: str, note: str) -> dict:
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if not isinstance(actor, str) or re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", actor) is None:
            raise AlertAuditError("actor必须是1到64位安全标识")
        if not isinstance(note, str) or len(note) > 512:
            raise AlertAuditError("note不能超过512字符")
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise AlertAuditError("clock返回值无效")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute(
                "SELECT 1 FROM alert_audit_events WHERE id=?", (event_id,)
            ).fetchone()
            if exists is None:
                raise AlertAuditError("审计事件不存在或已超出保留范围")
            previous = db.execute(
                "SELECT action FROM alert_audit_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1",
                (event_id,),
            ).fetchone()
            previous_action = previous["action"] if previous is not None else None
            if action == "acknowledged" and previous_action is not None:
                raise AlertAuditError("该事件已经确认，不能重复确认或重新确认")
            if action == "resolved" and previous_action != "acknowledged":
                raise AlertAuditError("事件必须先确认，才能标记解决")
            cursor = db.execute(
                "INSERT INTO alert_audit_reviews (event_id, action, actor, note, created_at) VALUES (?, ?, ?, ?, ?)",
                (event_id, action, actor, note.strip(), now),
            )
            review_id = cursor.lastrowid
        return {
            "review_id": review_id,
            "event_id": event_id,
            "action": action,
            "actor": actor,
            "note": note.strip(),
            "created_at": now,
        }

    def acknowledge(self, event_id: int, *, actor: str, note: str = "") -> dict:
        """追加一条操作人员确认记录；不修改原始告警或交易状态。"""
        return self._record_review(event_id, "acknowledged", actor, note)

    def resolve(self, event_id: int, *, actor: str, note: str) -> dict:
        """在已确认事件上追加解决记录；不代表交易风险自动解除。"""
        return self._record_review(event_id, "resolved", actor, note)

    def list_reviews(self, event_id: int, *, limit: int = 100) -> list[dict]:
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise AlertAuditError("limit必须在1到1000之间")
        with self._connect() as db:
            rows = db.execute(
                "SELECT id, event_id, action, actor, note, created_at FROM alert_audit_reviews WHERE event_id=? ORDER BY id DESC LIMIT ?",
                (event_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def review_status(self, event_id: int) -> str:
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        with self._connect() as db:
            exists = db.execute(
                "SELECT 1 FROM alert_audit_events WHERE id=?", (event_id,)
            ).fetchone()
            if exists is None:
                raise AlertAuditError("审计事件不存在或已超出保留范围")
            row = db.execute(
                "SELECT action FROM alert_audit_reviews WHERE event_id=? ORDER BY id DESC LIMIT 1",
                (event_id,),
            ).fetchone()
        return row["action"] if row is not None else "unreviewed"

    def status(self) -> dict:
        with self._connect() as db:
            row = db.execute("""SELECT COUNT(*) AS total,
                SUM(CASE WHEN delivery_status='failed' THEN 1 ELSE 0 END) AS failed,
                SUM(CASE WHEN delivery_status='delivered' THEN 1 ELSE 0 END) AS delivered
                FROM alert_audit_events""").fetchone()
        return {"total_events": int(row["total"] or 0), "failed_deliveries": int(row["failed"] or 0),
                "delivered": int(row["delivered"] or 0), "max_rows": self._max_rows}
