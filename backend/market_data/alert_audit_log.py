"""SQLite持久化告警审计日志；通知失败保留记录供复核和重试。"""
from __future__ import annotations
import json
import math
import re
import sqlite3
import threading
import time
from pathlib import Path

from backend.security.redaction import redact_sensitive_data
from typing import Callable


class AlertAuditError(RuntimeError):
    """告警审计配置、数据或存储操作无效。"""


class AlertDeliveryError(RuntimeError):
    """通知投递失败，并保留已经创建的投递审计事件ID。"""

    def __init__(self, message, event_id):
        super().__init__(message)
        self.event_id = event_id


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
            db.execute("""CREATE TABLE IF NOT EXISTS alert_audit_retry_queue (
                event_id INTEGER PRIMARY KEY REFERENCES alert_audit_events(id) ON DELETE CASCADE,
                attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                max_attempts INTEGER NOT NULL CHECK(max_attempts BETWEEN 1 AND 20),
                next_attempt_at REAL NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','processing','delivered','exhausted')),
                lease_until REAL,
                last_error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_alert_retry_due ON alert_audit_retry_queue(status, next_attempt_at, lease_until)")

    def __call__(self, event: dict) -> dict:
        if not isinstance(event, dict):
            raise AlertAuditError("event必须是对象")
        # Alert payloads are persisted and exposed through the read-only audit API.
        # Redact nested credential fields and bearer strings before storage or delivery.
        event = redact_sensitive_data(event)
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
            error_text = str(redact_sensitive_data(
                f"{type(error).__name__}: {error}"
            ))[:512]
            with self._lock, self._connect() as db:
                db.execute("""UPDATE alert_audit_events
                    SET delivery_status='failed', delivery_error=?, updated_at=? WHERE id=?""",
                    (error_text, float(self._clock()), event_id))
            raise AlertDeliveryError(error_text, event_id) from None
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
        """Serialize manual retries within this single-worker audit service."""
        with self._lock:
            return self._retry_failed_locked(event_id, actor=actor)

    def _retry_failed_locked(self, event_id: int, *, actor: str | None = None) -> dict:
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
            previous_retry = db.execute(
                "SELECT status FROM alert_audit_retries WHERE event_id=? ORDER BY id DESC LIMIT 1",
                (event_id,),
            ).fetchone()
        if previous_retry is not None and previous_retry["status"] == "delivered":
            raise AlertAuditError("该告警已成功重试，拒绝重复投递")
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
        except Exception as error:
            retry_event_id = getattr(error, "event_id", retry_event_id)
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


    def schedule_retry(self, event_id: int, *, max_attempts: int = 5,
                       initial_delay_seconds: float = 30.0) -> dict:
        """Schedule bounded automatic retries for one failed notification."""
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if isinstance(max_attempts, bool) or not isinstance(max_attempts, int) or not 1 <= max_attempts <= 20:
            raise AlertAuditError("max_attempts必须在1到20之间")
        if (isinstance(initial_delay_seconds, bool)
                or not isinstance(initial_delay_seconds, (int, float))
                or not math.isfinite(float(initial_delay_seconds))
                or not 1 <= float(initial_delay_seconds) <= 86_400):
            raise AlertAuditError("initial_delay_seconds必须在1到86400之间")
        if self._notifier is None:
            raise AlertAuditError("未配置notifier，不能安排自动重试")
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise AlertAuditError("clock返回值无效")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            event = db.execute(
                "SELECT delivery_status FROM alert_audit_events WHERE id=?",
                (event_id,),
            ).fetchone()
            if event is None:
                raise AlertAuditError("审计事件不存在或已超出保留范围")
            if event["delivery_status"] != "failed":
                raise AlertAuditError("仅允许安排failed状态的告警")
            existing = db.execute(
                "SELECT status, attempts, max_attempts FROM alert_audit_retry_queue WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if existing is not None:
                db.execute("COMMIT")
                return {"status": existing["status"], "event_id": event_id,
                        "attempts": existing["attempts"], "max_attempts": existing["max_attempts"],
                        "already_scheduled": True}
            db.execute(
                """INSERT INTO alert_audit_retry_queue
                (event_id, attempts, max_attempts, next_attempt_at, status,
                 lease_until, last_error, created_at, updated_at)
                VALUES (?, 0, ?, ?, 'pending', NULL, NULL, ?, ?)""",
                (event_id, max_attempts, now + float(initial_delay_seconds), now, now),
            )
        return {"status": "pending", "event_id": event_id, "attempts": 0,
                "max_attempts": max_attempts, "next_attempt_at": now + float(initial_delay_seconds)}

    def claim_due_retries(self, *, limit: int = 10, lease_seconds: float = 60.0) -> list[dict]:
        """Atomically claim due retries; expired processing leases can be reclaimed."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise AlertAuditError("limit必须在1到100之间")
        if (isinstance(lease_seconds, bool) or not isinstance(lease_seconds, (int, float))
                or not math.isfinite(float(lease_seconds)) or not 1 <= float(lease_seconds) <= 3600):
            raise AlertAuditError("lease_seconds必须在1到3600之间")
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise AlertAuditError("clock返回值无效")
        claimed = []
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT event_id, attempts, max_attempts FROM alert_audit_retry_queue
                WHERE (status='pending' AND next_attempt_at<=?)
                   OR (status='processing' AND lease_until<=?)
                ORDER BY next_attempt_at, event_id LIMIT ?""",
                (now, now, limit),
            ).fetchall()
            for row in rows:
                db.execute(
                    """UPDATE alert_audit_retry_queue
                    SET status='processing', lease_until=?, updated_at=?
                    WHERE event_id=?""",
                    (now + float(lease_seconds), now, row["event_id"]),
                )
                claimed.append({"event_id": row["event_id"], "attempts": row["attempts"],
                                "max_attempts": row["max_attempts"],
                                "lease_until": now + float(lease_seconds)})
        return claimed

    def finish_retry_attempt(self, event_id: int, *, delivered: bool,
                             error: str | None = None,
                             base_delay_seconds: float = 30.0,
                             maximum_delay_seconds: float = 3600.0) -> dict:
        """Finish a claimed attempt and apply bounded exponential backoff."""
        if isinstance(event_id, bool) or not isinstance(event_id, int) or event_id < 1:
            raise AlertAuditError("event_id必须是正整数")
        if not isinstance(delivered, bool):
            raise AlertAuditError("delivered必须是布尔值")
        if (isinstance(base_delay_seconds, bool) or not isinstance(base_delay_seconds, (int, float))
                or not math.isfinite(float(base_delay_seconds)) or not 1 <= float(base_delay_seconds) <= 3600
                or isinstance(maximum_delay_seconds, bool) or not isinstance(maximum_delay_seconds, (int, float))
                or not math.isfinite(float(maximum_delay_seconds))
                or not float(base_delay_seconds) <= float(maximum_delay_seconds) <= 86_400):
            raise AlertAuditError("重试退避参数无效")
        if error is not None and (not isinstance(error, str) or len(error) > 512):
            raise AlertAuditError("error不能超过512字符")
        now = float(self._clock())
        if not math.isfinite(now) or now < 0:
            raise AlertAuditError("clock返回值无效")
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT attempts, max_attempts, status FROM alert_audit_retry_queue WHERE event_id=?",
                (event_id,),
            ).fetchone()
            if row is None or row["status"] != "processing":
                raise AlertAuditError("重试任务不存在或未被当前worker领取")
            if delivered:
                db.execute(
                    """UPDATE alert_audit_retry_queue SET status='delivered',
                    lease_until=NULL, last_error=NULL, updated_at=? WHERE event_id=?""",
                    (now, event_id),
                )
                return {"status": "delivered", "event_id": event_id, "attempts": row["attempts"]}
            attempts = row["attempts"] + 1
            exhausted = attempts >= row["max_attempts"]
            delay = min(float(base_delay_seconds) * (2 ** max(0, attempts - 1)),
                        float(maximum_delay_seconds))
            db.execute(
                """UPDATE alert_audit_retry_queue SET attempts=?,
                status=?, next_attempt_at=?, lease_until=NULL, last_error=?, updated_at=?
                WHERE event_id=?""",
                (attempts, "exhausted" if exhausted else "pending",
                 now + delay, (error or "notification delivery failed")[:512], now, event_id),
            )
        return {"status": "exhausted" if exhausted else "pending",
                "event_id": event_id, "attempts": attempts,
                "next_attempt_at": None if exhausted else now + delay}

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
