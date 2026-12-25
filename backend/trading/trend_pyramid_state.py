"""Persistent, paper-only trend pyramid state machine (default disabled).

This module is an isolated research ledger. It does not submit orders and is
not wired into the live strategy pipeline. Each simulated add fill and its
position-state transition are committed atomically in one SQLite transaction.
Portfolio audit evidence is required on every attempted add; this module does
not claim cross-database atomicity with the unified portfolio ledger.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path


def _positive(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite and positive")
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{field} must be finite and positive")
    return number


def _nonnegative(value, field):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be finite and nonnegative")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return number


class TrendPyramidStateStore:
    """Atomic SQLite state/event store; feature_enabled must remain False."""

    def __init__(self, database_path, *, feature_enabled=False, clock_ms=None,
                 max_add_fraction=0.25, max_add_count=2):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path invalid")
        if not isinstance(feature_enabled, bool):
            raise ValueError("feature_enabled must be boolean")
        self.database_path = str(database_path)
        self.feature_enabled = feature_enabled
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        self.max_add_fraction = _positive(max_add_fraction, "max_add_fraction")
        if self.max_add_fraction > 0.25:
            raise ValueError("max_add_fraction cannot exceed 0.25")
        if isinstance(max_add_count, bool) or not isinstance(max_add_count, int) or not 1 <= max_add_count <= 2:
            raise ValueError("max_add_count must be 1 or 2")
        self.max_add_count = max_add_count
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        try:
            yield db
        finally:
            db.close()

    def _initialize(self):
        with self._connect() as db:
            if self.database_path != ":memory:":
                db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS trend_pyramid_positions (
                    position_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL CHECK(side IN ('long','short')),
                    base_quantity REAL NOT NULL CHECK(base_quantity > 0),
                    average_entry_price REAL NOT NULL CHECK(average_entry_price > 0),
                    current_quantity REAL NOT NULL CHECK(current_quantity >= base_quantity),
                    base_notional REAL NOT NULL CHECK(base_notional > 0),
                    current_notional REAL NOT NULL CHECK(current_notional >= base_notional),
                    stop_price REAL NOT NULL CHECK(stop_price > 0),
                    stop_risk REAL NOT NULL CHECK(stop_risk >= 0),
                    add_count INTEGER NOT NULL DEFAULT 0 CHECK(add_count BETWEEN 0 AND 2),
                    version INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK(status IN ('open','closed')),
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trend_pyramid_audit (
                    audit_id TEXT PRIMARY KEY,
                    position_id TEXT NOT NULL REFERENCES trend_pyramid_positions(position_id),
                    audit_version INTEGER NOT NULL,
                    audit_payload_hash TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trend_pyramid_fills (
                    fill_id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    position_id TEXT NOT NULL REFERENCES trend_pyramid_positions(position_id),
                    payload_hash TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    resulting_version INTEGER NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trend_pyramid_audit_no_update
                BEFORE UPDATE ON trend_pyramid_audit BEGIN
                    SELECT RAISE(ABORT, 'pyramid audit is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS trend_pyramid_audit_no_delete
                BEFORE DELETE ON trend_pyramid_audit BEGIN
                    SELECT RAISE(ABORT, 'pyramid audit is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS trend_pyramid_fills_no_update
                BEFORE UPDATE ON trend_pyramid_fills BEGIN
                    SELECT RAISE(ABORT, 'pyramid fill events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS trend_pyramid_fills_no_delete
                BEFORE DELETE ON trend_pyramid_fills BEGIN
                    SELECT RAISE(ABORT, 'pyramid fill events are immutable');
                END;
            """)

    def register_position(self, *, position_id, symbol, side, quantity, entry_price,
                          stop_price, now_ms=None):
        if not isinstance(position_id, str) or not position_id.strip() or len(position_id) > 128:
            raise ValueError("position_id invalid")
        if not isinstance(symbol, str) or not symbol.strip() or symbol != symbol.upper():
            raise ValueError("symbol invalid")
        if side not in {"long", "short"}:
            raise ValueError("side invalid")
        qty = _positive(quantity, "quantity")
        price = _positive(entry_price, "entry_price")
        stop = _positive(stop_price, "stop_price")
        if (side == "long" and stop >= price) or (side == "short" and stop <= price):
            raise ValueError("initial stop must be on the protective side of entry")
        risk = abs(price - stop) * qty
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""INSERT INTO trend_pyramid_positions
                    (position_id,symbol,side,base_quantity,average_entry_price,current_quantity,base_notional,
                     current_notional,stop_price,stop_risk,add_count,version,status,
                     created_at_ms,updated_at_ms)
                    VALUES (?,?,?,?,?,?,?,?,?,?,0,0,'open',?,?)""",
                    (position_id.strip(), symbol, side, qty, price, qty, qty*price, qty*price,
                     stop, risk, now, now))
                db.commit()
            except Exception:
                db.rollback()
                raise
        return self.get_position(position_id)

    def get_position(self, position_id):
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM trend_pyramid_positions WHERE position_id=?",
                (position_id,),
            ).fetchone()
        return dict(row) if row else None

    def apply_add_fill(self, *, position_id, event_id, fill_id, quantity, price,
                       mark_price, estimated_exit_cost_quote, accrued_costs_quote,
                       proposed_stop_price, expected_version, portfolio_audit, now_ms=None):
        """Apply one already-simulated fill; never submits or requests an order."""
        if not self.feature_enabled:
            return {"status": "blocked", "reason": "trend_pyramid_feature_disabled",
                    "order_submission_enabled": False, "trading_authorized": False}
        for value, name in ((event_id, "event_id"), (fill_id, "fill_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise ValueError(f"{name} invalid")
        qty = _positive(quantity, "quantity")
        fill_price = _positive(price, "price")
        mark = _positive(mark_price, "mark_price")
        exit_cost = _nonnegative(estimated_exit_cost_quote, "estimated_exit_cost_quote")
        accrued_costs = _nonnegative(accrued_costs_quote, "accrued_costs_quote")
        proposed_stop = _positive(proposed_stop_price, "proposed_stop_price")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version invalid")
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        if not isinstance(portfolio_audit, dict):
            raise ValueError("portfolio_audit required")
        required = ("audit_id", "version", "status", "passed", "max_total_risk",
                    "projected_total_risk", "risk_budget_hash", "created_at_ms")
        if any(key not in portfolio_audit for key in required):
            raise ValueError("portfolio audit evidence incomplete")
        if (portfolio_audit["status"] != "success" or portfolio_audit["passed"] is not True
                or not isinstance(portfolio_audit["audit_id"], str)
                or not portfolio_audit["audit_id"].strip()
                or isinstance(portfolio_audit["version"], bool)
                or not isinstance(portfolio_audit["version"], int)
                or portfolio_audit["version"] < 0
                or not isinstance(portfolio_audit["risk_budget_hash"], str)
                or not portfolio_audit["risk_budget_hash"].strip()
                or isinstance(portfolio_audit["created_at_ms"], bool)
                or not isinstance(portfolio_audit["created_at_ms"], int)
                or portfolio_audit["created_at_ms"] > now
                or now - portfolio_audit["created_at_ms"] > 5_000):
            return {"status": "blocked", "reason": "portfolio_risk_audit_not_passed",
                    "order_submission_enabled": False, "trading_authorized": False}
        max_risk = _positive(portfolio_audit["max_total_risk"], "max_total_risk")
        projected_risk = _nonnegative(portfolio_audit["projected_total_risk"], "projected_total_risk")
        if projected_risk > max_risk:
            return {"status": "blocked", "reason": "portfolio_risk_budget_exceeded",
                    "order_submission_enabled": False, "trading_authorized": False}
        audit_payload = {
            "audit_id": portfolio_audit["audit_id"],
            "version": portfolio_audit["version"],
            "risk_budget_hash": portfolio_audit["risk_budget_hash"],
            "projected_total_risk": projected_risk,
            "max_total_risk": max_risk,
            "created_at_ms": portfolio_audit["created_at_ms"],
        }
        audit_hash = hashlib.sha256(json.dumps(audit_payload, sort_keys=True).encode()).hexdigest()
        payload = {
            "position_id": position_id, "event_id": event_id, "fill_id": fill_id,
            "quantity": qty, "price": fill_price, "mark_price": mark,
            "estimated_exit_cost_quote": exit_cost, "accrued_costs_quote": accrued_costs,
            "proposed_stop_price": proposed_stop, "expected_version": expected_version,
            "audit_hash": audit_hash,
        }
        payload_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                duplicate = db.execute(
                    "SELECT payload_hash,position_id FROM trend_pyramid_fills WHERE event_id=? OR fill_id=?",
                    (event_id, fill_id),
                ).fetchone()
                if duplicate:
                    if duplicate["payload_hash"] == payload_hash and duplicate["position_id"] == position_id:
                        db.commit()
                        return {"status": "duplicate", "idempotent": True,
                                "order_submission_enabled": False, "trading_authorized": False}
                    raise ValueError("conflicting duplicate fill/event identifier")
                row = db.execute(
                    "SELECT * FROM trend_pyramid_positions WHERE position_id=?",
                    (position_id,),
                ).fetchone()
                if row is None or row["status"] != "open":
                    raise ValueError("position missing or closed")
                if row["version"] != expected_version:
                    raise ValueError("stale position version")
                if row["add_count"] >= self.max_add_count:
                    return self._rollback_result(db, "maximum_add_count_reached")
                directional_move = (
                    mark - row["average_entry_price"] if row["side"] == "long"
                    else row["average_entry_price"] - mark
                )
                net_unrealized = directional_move * row["current_quantity"] - exit_cost - accrued_costs
                if net_unrealized <= 0:
                    return self._rollback_result(db, "position_must_have_positive_net_unrealized_pnl")
                add_notional = qty * fill_price
                if add_notional > row["current_notional"] * self.max_add_fraction + 1e-9:
                    return self._rollback_result(db, "add_size_exceeds_small_add_limit")
                if row["side"] == "long" and (
                    proposed_stop <= row["stop_price"] or proposed_stop >= mark
                ):
                    return self._rollback_result(db, "long_stop_must_tighten_without_crossing_mark")
                if row["side"] == "short" and (
                    proposed_stop >= row["stop_price"] or proposed_stop <= mark
                ):
                    return self._rollback_result(db, "short_stop_must_tighten_without_crossing_mark")
                if row["side"] == "long" and fill_price <= proposed_stop:
                    return self._rollback_result(db, "fill_not_above_protective_stop")
                if row["side"] == "short" and fill_price >= proposed_stop:
                    return self._rollback_result(db, "fill_not_below_protective_stop")
                new_qty = row["current_quantity"] + qty
                new_notional = row["current_notional"] + add_notional
                new_average = (
                    row["average_entry_price"] * row["current_quantity"] + fill_price * qty
                ) / new_qty
                next_stop_risk = (
                    max(0.0, new_average - proposed_stop) * new_qty
                    if row["side"] == "long"
                    else max(0.0, proposed_stop - new_average) * new_qty
                )
                if next_stop_risk > row["stop_risk"] + 1e-9:
                    return self._rollback_result(db, "combined_stop_risk_must_not_increase")
                new_version = row["version"] + 1
                db.execute("""INSERT INTO trend_pyramid_audit
                    (audit_id,position_id,audit_version,audit_payload_hash,created_at_ms)
                    VALUES (?,?,?,?,?)""",
                    (portfolio_audit["audit_id"], position_id,
                     portfolio_audit["version"], audit_hash, now))
                db.execute("""INSERT INTO trend_pyramid_fills
                    (fill_id,event_id,position_id,payload_hash,quantity,price,resulting_version,created_at_ms)
                    VALUES (?,?,?,?,?,?,?,?)""",
                    (fill_id, event_id, position_id, payload_hash, qty, fill_price,
                     new_version, now))
                db.execute("""UPDATE trend_pyramid_positions SET current_quantity=?,
                    average_entry_price=?,current_notional=?,stop_price=?,stop_risk=?,
                    add_count=add_count+1,version=?,updated_at_ms=?
                    WHERE position_id=? AND version=?""",
                    (new_qty, new_average, new_notional, proposed_stop, next_stop_risk,
                     new_version, now, position_id, expected_version))
                if db.total_changes < 3:
                    raise RuntimeError("atomic pyramid state transition failed")
                db.commit()
                return {"status": "success", "idempotent": False,
                        "position": self.get_position(position_id),
                        "portfolio_audit_id": portfolio_audit["audit_id"],
                        "order_submission_enabled": False, "trading_authorized": False}
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def _rollback_result(db, reason):
        db.rollback()
        return {"status": "blocked", "reason": reason,
                "order_submission_enabled": False, "trading_authorized": False}
