"""普通模拟订单状态机。

仅用于 paper trading：不连接交易所私有接口，不发送真实订单。
SQLite BEGIN IMMEDIATE + version CAS 保证多 worker 更新串行化。
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any


class PaperOrderStatus(str, Enum):
    NEW = "NEW"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


TERMINAL_STATUSES = {
    PaperOrderStatus.FILLED.value,
    PaperOrderStatus.CANCELLED.value,
    PaperOrderStatus.REJECTED.value,
    PaperOrderStatus.EXPIRED.value,
}

_ALLOWED_TRANSITIONS = {
    "NEW": {"SUBMITTED", "CANCELLED", "REJECTED", "EXPIRED"},
    "SUBMITTED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "EXPIRED"},
    "PARTIALLY_FILLED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "CANCELLED", "REJECTED", "EXPIRED"},
    "CANCEL_PENDING": {"PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED", "EXPIRED"},
    "FILLED": set(), "CANCELLED": set(), "REJECTED": set(), "EXPIRED": set(),
}


def _number(value: Any, field: str, *, allow_zero: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是有限数字")
    result = float(value)
    if not math.isfinite(result) or (result < 0 if allow_zero else result <= 0):
        raise ValueError(f"{field} 数值无效")
    return result


@dataclass(frozen=True)
class PaperOrder:
    order_id: str
    symbol: str
    side: str
    quantity: float
    status: str
    filled_quantity: float
    average_fill_price: float | None
    created_at: float
    updated_at: float
    version: int
    rejection_reason: str | None = None

    @property
    def remaining_quantity(self) -> float:
        return max(0.0, self.quantity - self.filled_quantity)

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES


class PaperOrderStateStore:
    """具备幂等事件、单调成交量、终态保护和乐观并发控制的纸面订单存储。"""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path 必须是有效路径")
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        connection = sqlite3.connect(
            self.database_path, timeout=10, isolation_level=None
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        if self.database_path != ":memory:":
            connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS paper_orders (
                    order_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK(quantity > 0),
                    status TEXT NOT NULL,
                    filled_quantity REAL NOT NULL DEFAULT 0
                        CHECK(filled_quantity >= 0 AND filled_quantity <= quantity),
                    average_fill_price REAL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    rejection_reason TEXT
                );
                CREATE TABLE IF NOT EXISTS paper_order_events (
                    event_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL REFERENCES paper_orders(order_id),
                    payload_hash TEXT NOT NULL,
                    from_status TEXT NOT NULL,
                    to_status TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_paper_order_events_order
                    ON paper_order_events(order_id, created_at);
            """)

    @staticmethod
    def _from_row(row: sqlite3.Row) -> PaperOrder:
        return PaperOrder(**dict(row))

    def register_order(self, order_id: str, symbol: str, side: str, quantity: float,
                     *, created_at: float | None = None) -> PaperOrder:
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 不能为空")
        if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
            raise ValueError("symbol 必须是大写交易对")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side 必须是 BUY 或 SELL")
        qty = _number(quantity, "quantity")
        timestamp = time.time() if created_at is None else _number(created_at, "created_at", allow_zero=True)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """INSERT INTO paper_orders
                    (order_id, symbol, side, quantity, status, filled_quantity,
                     created_at, updated_at, version)
                    VALUES (?, ?, ?, ?, 'NEW', 0, ?, ?, 0)""",
                    (order_id, symbol, side, qty, timestamp, timestamp),
                )
                row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                db.commit()
                return self._from_row(row)
            except sqlite3.IntegrityError as error:
                db.rollback()
                raise ValueError(f"订单已存在或数据无效：{order_id}") from error
            except Exception:
                db.rollback()
                raise

    def get_order(self, order_id: str) -> PaperOrder | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
        return self._from_row(row) if row else None

    def list_orders(self, *, active_only: bool = False, limit: int = 500) -> list[PaperOrder]:
        """按创建时间列出订单；active_only 仅返回需要恢复核对的非终态订单。"""
        if not isinstance(active_only, bool):
            raise ValueError("active_only 必须是布尔值")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit 必须是 1 到 5000 之间的整数")
        query = "SELECT * FROM paper_orders"
        params = ()
        if active_only:
            query += " WHERE status NOT IN ('FILLED', 'CANCELLED', 'REJECTED', 'EXPIRED')"
        query += " ORDER BY created_at, order_id LIMIT ?"
        params = (limit,)
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [self._from_row(row) for row in rows]

    def list_events(self, order_id: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute(
                """SELECT event_id, order_id, from_status, to_status, created_at
                   FROM paper_order_events WHERE order_id = ?
                   ORDER BY created_at, event_id""", (order_id,)
            ).fetchall()
        return [dict(row) for row in rows]

    def apply_event(self, order_id: str, *, event_id: str, status: str,
                    filled_quantity: float | None = None,
                    average_fill_price: float | None = None,
                    rejection_reason: str | None = None,
                    expected_version: int | None = None,
                    event_time: float | None = None) -> PaperOrder:
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 不能为空")
        target = status.value if isinstance(status, PaperOrderStatus) else status
        if target not in _ALLOWED_TRANSITIONS:
            raise ValueError("未知订单状态")
        timestamp = time.time() if event_time is None else _number(event_time, "event_time", allow_zero=True)
        if rejection_reason is not None and not isinstance(rejection_reason, str):
            raise ValueError("rejection_reason 必须是字符串")

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                if row is None:
                    raise KeyError(f"订单不存在：{order_id}")
                old = self._from_row(row)
                requested_fill = old.filled_quantity if filled_quantity is None else _number(
                    filled_quantity, "filled_quantity", allow_zero=True
                )
                requested_avg = old.average_fill_price if average_fill_price is None else _number(
                    average_fill_price, "average_fill_price"
                )
                payload = {
                    "order_id": order_id, "status": target,
                    "filled_quantity": requested_fill, "average_fill_price": requested_avg,
                    "rejection_reason": rejection_reason, "expected_version": expected_version,
                }
                digest = hashlib.sha256(
                    json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
                ).hexdigest()
                prior_event = db.execute(
                    "SELECT payload_hash FROM paper_order_events WHERE event_id = ?", (event_id,)
                ).fetchone()
                if prior_event:
                    if prior_event["payload_hash"] != digest:
                        raise ValueError("event_id 已被不同内容使用")
                    db.commit()
                    return old

                if expected_version is not None and (
                    isinstance(expected_version, bool) or not isinstance(expected_version, int)
                    or expected_version != old.version
                ):
                    raise RuntimeError("订单版本冲突，拒绝使用过期状态更新")
                if old.is_terminal:
                    raise ValueError("订单已处于终态，拒绝后续状态变更")
                if target not in _ALLOWED_TRANSITIONS[old.status]:
                    raise ValueError(f"非法订单状态转换：{old.status} -> {target}")
                if requested_fill < old.filled_quantity:
                    raise ValueError("累计成交量不能倒退")
                if requested_fill > old.quantity:
                    raise ValueError("累计成交量不能超过订单数量")
                if requested_fill > 0 and requested_avg is None:
                    raise ValueError("已有成交量时必须提供有效成交均价")
                if requested_fill == 0 and requested_avg is not None:
                    raise ValueError("零成交量订单不能设置成交均价")
                if target == "PARTIALLY_FILLED" and not (0 < requested_fill < old.quantity):
                    raise ValueError("部分成交状态必须满足 0 < 成交量 < 订单量")
                if target == "FILLED" and not math.isclose(
                    requested_fill, old.quantity, rel_tol=1e-9, abs_tol=1e-12
                ):
                    raise ValueError("FILLED 状态要求累计成交量等于订单数量")
                if target in {"SUBMITTED", "CANCEL_PENDING"} and requested_fill != old.filled_quantity:
                    raise ValueError("该状态转换不能改变累计成交量")
                if target == "REJECTED" and requested_fill > 0:
                    raise ValueError("存在成交的订单不能标记为 REJECTED")
                if target == "REJECTED" and not rejection_reason:
                    raise ValueError("REJECTED 必须记录原因")
                if target != "REJECTED" and rejection_reason is not None:
                    raise ValueError("仅 REJECTED 状态允许填写拒绝原因")
                if timestamp < old.updated_at:
                    raise ValueError("订单事件时间不能早于上一次状态更新时间")

                updated_count = db.execute(
                    """UPDATE paper_orders SET status = ?, filled_quantity = ?,
                       average_fill_price = ?, updated_at = ?, version = version + 1,
                       rejection_reason = ? WHERE order_id = ? AND version = ?""",
                    (target, requested_fill, requested_avg, timestamp,
                     rejection_reason, order_id, old.version),
                ).rowcount
                if updated_count != 1:
                    raise RuntimeError("订单版本 CAS 冲突")
                db.execute(
                    """INSERT INTO paper_order_events
                       (event_id, order_id, payload_hash, from_status, to_status, created_at)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (event_id, order_id, digest, old.status, target, timestamp),
                )
                updated = db.execute("SELECT * FROM paper_orders WHERE order_id = ?", (order_id,)).fetchone()
                db.commit()
                return self._from_row(updated)
            except Exception:
                db.rollback()
                raise

    def expire_order(self, order_id: str, *, event_id: str, now: float | None = None,
                     timeout_seconds: float = 30.0) -> PaperOrder:
        timeout = _number(timeout_seconds, "timeout_seconds")
        current_time = time.time() if now is None else _number(now, "now", allow_zero=True)
        order = self.get_order(order_id)
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")
        if order.is_terminal:
            return order
        if current_time - order.created_at < timeout:
            raise ValueError("订单尚未达到超时期限")
        return self.apply_event(
            order_id, event_id=event_id, status="EXPIRED",
            filled_quantity=order.filled_quantity,
            average_fill_price=order.average_fill_price,
            event_time=max(current_time, order.updated_at),
            expected_version=order.version,
        )

    def get_recovery_status(self, order_id: str) -> dict:
        order = self.get_order(order_id)
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")
        if order.status == "NEW":
            action = "safe_to_submit"
        elif order.status in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            action = "reconcile_before_action"
        else:
            action = "terminal_no_replay"
        return {
            "mode": "paper_only", "order_id": order.order_id,
            "status": order.status, "version": order.version,
            "filled_quantity": order.filled_quantity,
            "remaining_quantity": order.remaining_quantity,
            "is_terminal": order.is_terminal,
            "recovery_action": action,
            "automatic_resubmit_allowed": order.status == "NEW",
        }
