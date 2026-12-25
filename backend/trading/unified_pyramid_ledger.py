"""Trend pyramid paper fills committed inside the unified portfolio ledger.

This coordinator deliberately uses the UnifiedPaperPortfolioLedger's database
and transaction boundary. It never submits orders. All open positions must be
registered in the shared risk-position registry before a pyramid add is
considered; incomplete portfolio snapshots fail closed.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import nullcontext
from decimal import Decimal

from backend.risk.unified_portfolio_risk import UnifiedPortfolioRiskManager
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger


def _number(value, name, *, positive=False, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be finite numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite numeric")
    if positive and result <= 0:
        raise ValueError(f"{name} must be positive")
    if nonnegative and result < 0:
        raise ValueError(f"{name} must be nonnegative")
    return result


class UnifiedPortfolioPyramidLedger:
    """Atomic paper-only pyramid coordinator sharing the unified ledger DB."""

    def __init__(self, ledger, *, risk_manager=None, feature_enabled=False,
                 max_add_fraction=0.25, max_add_count=2, clock_ms=None):
        if not isinstance(ledger, UnifiedPaperPortfolioLedger):
            raise ValueError("a UnifiedPaperPortfolioLedger instance is required")
        if not isinstance(feature_enabled, bool):
            raise ValueError("feature_enabled must be boolean")
        self.ledger = ledger
        self.risk_manager = risk_manager or UnifiedPortfolioRiskManager()
        if not isinstance(self.risk_manager, UnifiedPortfolioRiskManager):
            raise ValueError("risk_manager must be UnifiedPortfolioRiskManager")
        self.feature_enabled = feature_enabled
        self.max_add_fraction = _number(max_add_fraction, "max_add_fraction", positive=True)
        if self.max_add_fraction > 0.25:
            raise ValueError("max_add_fraction cannot exceed 0.25")
        if isinstance(max_add_count, bool) or not isinstance(max_add_count, int) or not 1 <= max_add_count <= 2:
            raise ValueError("max_add_count must be 1 or 2")
        self.max_add_count = max_add_count
        self.clock_ms = clock_ms or ledger._now
        with ledger._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS portfolio_risk_positions (
                    position_id TEXT PRIMARY KEY,
                    risk_payload_json TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK(quantity > 0),
                    average_entry_price REAL NOT NULL CHECK(average_entry_price > 0),
                    mark_price REAL NOT NULL CHECK(mark_price > 0),
                    stop_price REAL NOT NULL CHECK(stop_price > 0),
                    mark_time_ms INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL CHECK(status IN ('open','closed')),
                    version INTEGER NOT NULL DEFAULT 0,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_risk_snapshot_attestations (
                    snapshot_id TEXT PRIMARY KEY,
                    positions_hash TEXT NOT NULL,
                    positions_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_risk_snapshot_no_update
                BEFORE UPDATE ON portfolio_risk_snapshot_attestations BEGIN
                    SELECT RAISE(ABORT, 'risk snapshot attestations are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_risk_snapshot_no_delete
                BEFORE DELETE ON portfolio_risk_snapshot_attestations BEGIN
                    SELECT RAISE(ABORT, 'risk snapshot attestations are immutable');
                END;
                CREATE TABLE IF NOT EXISTS portfolio_risk_position_reservations (
                    position_id TEXT PRIMARY KEY REFERENCES portfolio_risk_positions(position_id),
                    reservation_id TEXT NOT NULL UNIQUE REFERENCES portfolio_reservations(reservation_id)
                );
                CREATE TABLE IF NOT EXISTS portfolio_risk_mark_updates (
                    event_id TEXT PRIMARY KEY,
                    position_id TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    mark_price REAL NOT NULL,
                    mark_time_ms INTEGER NOT NULL,
                    resulting_version INTEGER NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_risk_mark_updates_no_update
                BEFORE UPDATE ON portfolio_risk_mark_updates BEGIN
                    SELECT RAISE(ABORT, 'risk mark updates are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_risk_mark_updates_no_delete
                BEFORE DELETE ON portfolio_risk_mark_updates BEGIN
                    SELECT RAISE(ABORT, 'risk mark updates are immutable');
                END;
                CREATE TABLE IF NOT EXISTS portfolio_trend_pyramid_state (
                    position_id TEXT PRIMARY KEY REFERENCES portfolio_risk_positions(position_id),
                    add_count INTEGER NOT NULL DEFAULT 0 CHECK(add_count BETWEEN 0 AND 2),
                    base_notional REAL NOT NULL CHECK(base_notional > 0),
                    current_notional REAL NOT NULL CHECK(current_notional >= base_notional)
                );
                CREATE TABLE IF NOT EXISTS portfolio_trend_pyramid_intents (
                    intent_id TEXT PRIMARY KEY,
                    position_id TEXT NOT NULL REFERENCES portfolio_risk_positions(position_id),
                    base_position_notional REAL NOT NULL CHECK(base_position_notional > 0),
                    cumulative_notional REAL NOT NULL DEFAULT 0 CHECK(cumulative_notional >= 0),
                    cumulative_quantity REAL NOT NULL DEFAULT 0 CHECK(cumulative_quantity >= 0),
                    status TEXT NOT NULL CHECK(status IN ('open','completed')),
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_trend_pyramid_fills (
                    fill_id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    position_id TEXT NOT NULL REFERENCES portfolio_risk_positions(position_id),
                    intent_id TEXT NOT NULL DEFAULT '',
                    payload_hash TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    fee_quote REAL NOT NULL,
                    resulting_version INTEGER NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_pyramid_risk_audits (
                    event_id TEXT PRIMARY KEY,
                    position_id TEXT NOT NULL,
                    risk_snapshot_hash TEXT NOT NULL,
                    risk_result_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_pyramid_audit_no_update
                BEFORE UPDATE ON portfolio_pyramid_risk_audits BEGIN
                    SELECT RAISE(ABORT, 'pyramid risk audits are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_pyramid_audit_no_delete
                BEFORE DELETE ON portfolio_pyramid_risk_audits BEGIN
                    SELECT RAISE(ABORT, 'pyramid risk audits are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_pyramid_fills_no_update
                BEFORE UPDATE ON portfolio_trend_pyramid_fills BEGIN
                    SELECT RAISE(ABORT, 'pyramid fills are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_pyramid_fills_no_delete
                BEFORE DELETE ON portfolio_trend_pyramid_fills BEGIN
                    SELECT RAISE(ABORT, 'pyramid fills are immutable');
                END;
            """)
            position_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(portfolio_risk_positions)"
            ).fetchall()}
            if "mark_time_ms" not in position_columns:
                db.execute("ALTER TABLE portfolio_risk_positions ADD COLUMN mark_time_ms INTEGER NOT NULL DEFAULT 0")
            fill_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(portfolio_trend_pyramid_fills)"
            ).fetchall()}
            if "intent_id" not in fill_columns:
                db.execute("ALTER TABLE portfolio_trend_pyramid_fills ADD COLUMN intent_id TEXT NOT NULL DEFAULT ''")

    def register_position(self, *, position_id, reservation_id, risk_position, quantity,
                          entry_price, mark_price, stop_price, mark_time_ms=None, now_ms=None):
        if not isinstance(position_id, str) or not position_id.strip() or len(position_id) > 128:
            raise ValueError("position_id invalid")
        if not isinstance(reservation_id, str) or not reservation_id.strip() or len(reservation_id) > 128:
            raise ValueError("reservation_id invalid")
        if not isinstance(risk_position, dict):
            raise ValueError("risk_position must be a complete unified-risk position")
        qty = _number(quantity, "quantity", positive=True)
        entry = _number(entry_price, "entry_price", positive=True)
        mark = _number(mark_price, "mark_price", positive=True)
        stop = _number(stop_price, "stop_price", positive=True)
        side = risk_position.get("side")
        if side not in {"long", "short"}:
            raise ValueError("risk position side invalid")
        if (side == "long" and not stop < entry) or (side == "short" and not stop > entry):
            raise ValueError("initial stop must be on protective side of entry")
        risk = dict(risk_position)
        risk["notional_base"] = _number(risk.get("notional_base"), "notional_base", positive=True)
        risk["margin_required_base"] = _number(risk.get("margin_required_base"), "margin_required_base", positive=True)
        risk["stop_risk_base"] = _number(risk.get("stop_risk_base"), "stop_risk_base", positive=True)
        risk["gap_stress_loss_base"] = _number(risk.get("gap_stress_loss_base", 0), "gap_stress_loss_base", nonnegative=True)
        quote_rate = _number(risk.get("quote_to_base_rate"), "quote_to_base_rate", positive=True)
        risk["quote_to_base_rate"] = quote_rate
        self.risk_manager._position(risk, 0)
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        mark_time = now if mark_time_ms is None else mark_time_ms
        if (isinstance(mark_time, bool) or not isinstance(mark_time, int)
                or mark_time > now or now - mark_time > 5_000):
            raise ValueError("initial mark price must have a fresh timestamp")
        if (side == "long" and mark <= stop) or (side == "short" and mark >= stop):
            raise ValueError("current mark has already crossed the protective stop")
        if risk["quote_currency"] == "USDT":
            if not math.isclose(quote_rate, 1.0, rel_tol=0, abs_tol=1e-9):
                raise ValueError("USDT quote_to_base_rate must equal 1")
        else:
            fx_time = risk.get("fx_timestamp_ms")
            if (isinstance(fx_time, bool) or not isinstance(fx_time, int)
                    or fx_time > now or now - fx_time > 5_000 or not risk["fx_rate_fresh"]):
                raise ValueError("non-USDT risk position requires a fresh point-in-time FX rate")
        minimum_notional = qty * mark * quote_rate
        minimum_stop_risk = abs(entry - stop) * qty * quote_rate
        if risk["notional_base"] + 1e-9 < minimum_notional:
            raise ValueError("risk notional understates quantity times mark price")
        if risk["stop_risk_base"] + 1e-9 < minimum_stop_risk:
            raise ValueError("risk stop loss understates structural stop distance")
        payload = json.dumps(risk, sort_keys=True, separators=(",", ":"))
        required_margin_quote = Decimal(str(risk["margin_required_base"])) / Decimal(str(quote_rate))
        with self.ledger._transaction() as db:
            reservation = db.execute("""SELECT asset_class,currency,remaining,status
                FROM portfolio_reservations WHERE reservation_id=?""",
                (reservation_id.strip(),)).fetchone()
            if (reservation is None or reservation["status"] != "open"
                    or reservation["currency"] != risk["quote_currency"]
                    or reservation["asset_class"] != risk["asset_class"]
                    or Decimal(reservation["remaining"]) < required_margin_quote):
                raise ValueError("position requires a matching open unified-ledger margin reservation")
            db.execute("""INSERT INTO portfolio_risk_positions
                (position_id,risk_payload_json,quantity,average_entry_price,mark_price,
                 stop_price,mark_time_ms,status,version,updated_at_ms)
                VALUES(?,?,?,?,?,?,?,'open',0,?)""",
                (position_id.strip(), payload, qty, entry, mark, stop, mark_time, now))
            db.execute("""INSERT INTO portfolio_risk_position_reservations
                (position_id,reservation_id) VALUES(?,?)""",
                (position_id.strip(), reservation_id.strip()))
            notional = risk["notional_base"]
            db.execute("""INSERT INTO portfolio_trend_pyramid_state
                (position_id,add_count,base_notional,current_notional)
                VALUES(?,0,?,?)""", (position_id.strip(), notional, notional))
        return self.get_position(position_id)

    def refresh_position_mark(self, *, position_id, event_id, mark_price,
                              mark_time_ms, expected_version, quote_to_base_rate=None,
                              fx_timestamp_ms=None, now_ms=None):
        """Persist a fresh mark with CAS so portfolio snapshots cannot reuse stale prices."""
        if not isinstance(position_id, str) or not position_id.strip() or len(position_id) > 128:
            raise ValueError("position_id invalid")
        if not isinstance(event_id, str) or not event_id.strip() or len(event_id) > 128:
            raise ValueError("event_id invalid")
        mark = _number(mark_price, "mark_price", positive=True)
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version invalid")
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        if (isinstance(mark_time_ms, bool) or not isinstance(mark_time_ms, int)
                or mark_time_ms <= 0 or mark_time_ms > now or now - mark_time_ms > 5_000):
            return {"status": "blocked", "reason": "stale_or_missing_mark_price",
                    "paper_only": True, "trading_authorized": False}
        payload = {
            "position_id": position_id.strip(), "mark_price": mark,
            "mark_time_ms": mark_time_ms, "expected_version": expected_version,
            "quote_to_base_rate": quote_to_base_rate,
            "fx_timestamp_ms": fx_timestamp_ms,
        }
        digest = hashlib.sha256(json.dumps(
            payload, sort_keys=True, separators=(",", ":")
        ).encode()).hexdigest()
        with self.ledger._transaction() as db:
            prior = db.execute(
                "SELECT payload_hash FROM portfolio_risk_mark_updates WHERE event_id=?",
                (event_id.strip(),),
            ).fetchone()
            if prior is not None:
                if prior["payload_hash"] == digest:
                    return {"status": "duplicate", "idempotent": True,
                            "paper_only": True, "trading_authorized": False}
                raise ValueError("conflicting duplicate mark update")
            row = db.execute(
                "SELECT * FROM portfolio_risk_positions WHERE position_id=?",
                (position_id.strip(),),
            ).fetchone()
            if row is None or row["status"] != "open":
                return {"status": "blocked", "reason": "open_position_not_found",
                        "paper_only": True, "trading_authorized": False}
            if row["version"] != expected_version:
                return {"status": "blocked", "reason": "stale_unified_position_version",
                        "paper_only": True, "trading_authorized": False}
            risk = json.loads(row["risk_payload_json"])
            side = risk["side"]
            if (side == "long" and mark <= row["stop_price"]) or (
                side == "short" and mark >= row["stop_price"]
            ):
                return {"status": "blocked", "reason": "protective_stop_breached",
                        "paper_only": True, "trading_authorized": False}
            if risk["quote_currency"] == "USDT":
                if quote_to_base_rate is not None and not math.isclose(
                    _number(quote_to_base_rate, "quote_to_base_rate", positive=True),
                    1.0, rel_tol=0, abs_tol=1e-9,
                ):
                    raise ValueError("USDT quote_to_base_rate must equal 1")
                rate = 1.0
                risk["quote_to_base_rate"] = 1.0
            else:
                rate = _number(quote_to_base_rate, "quote_to_base_rate", positive=True)
                if (isinstance(fx_timestamp_ms, bool) or not isinstance(fx_timestamp_ms, int)
                        or fx_timestamp_ms <= 0 or fx_timestamp_ms > now
                        or now - fx_timestamp_ms > 5_000):
                    return {"status": "blocked", "reason": "stale_or_missing_fx_mark",
                            "paper_only": True, "trading_authorized": False}
                risk["quote_to_base_rate"] = rate
                risk["fx_timestamp_ms"] = fx_timestamp_ms
                risk["fx_rate_fresh"] = True
            risk["notional_base"] = max(
                float(risk["notional_base"]), row["quantity"] * mark * rate,
            )
            risk["stop_risk_base"] = max(
                float(risk["stop_risk_base"]),
                abs(row["average_entry_price"] - row["stop_price"]) * row["quantity"] * rate,
            )
            claimed = self.ledger._claim_event(
                db, event_id.strip(), "portfolio_position_mark", payload,
            )
            if not claimed:
                raise ValueError("portfolio event id already used")
            resulting_version = expected_version + 1
            db.execute(
                """INSERT INTO portfolio_risk_mark_updates
                   (event_id,position_id,payload_hash,mark_price,mark_time_ms,
                    resulting_version,created_at_ms) VALUES(?,?,?,?,?,?,?)""",
                (event_id.strip(), position_id.strip(), digest, mark, mark_time_ms,
                 resulting_version, now),
            )
            db.execute(
                """UPDATE portfolio_risk_positions SET risk_payload_json=?,
                   mark_price=?,mark_time_ms=?,version=version+1,updated_at_ms=?
                   WHERE position_id=? AND version=?""",
                (json.dumps(risk, sort_keys=True, separators=(",", ":")),
                 mark, mark_time_ms, now, position_id.strip(), expected_version),
            )
        return {"status": "success", "idempotent": False,
                "position": self.get_position(position_id.strip()),
                "paper_only": True, "trading_authorized": False}

    def attest_portfolio_snapshot(self, *, snapshot_id, expected_position_versions,
                                  now_ms=None):
        """Attest the complete open-position ID/version set from the portfolio orchestrator."""
        if not isinstance(snapshot_id, str) or not snapshot_id.strip() or len(snapshot_id) > 128:
            raise ValueError("snapshot_id invalid")
        if not isinstance(expected_position_versions, dict):
            raise ValueError("expected_position_versions must be a mapping")
        normalized = {}
        for position_id, version in expected_position_versions.items():
            if (not isinstance(position_id, str) or not position_id.strip()
                    or isinstance(version, bool) or not isinstance(version, int) or version < 0):
                raise ValueError("invalid expected position version")
            normalized[position_id] = version
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(encoded.encode()).hexdigest()
        with self.ledger._transaction() as db:
            rows = db.execute("""SELECT position_id,version,mark_time_ms FROM portfolio_risk_positions
                WHERE status='open' ORDER BY position_id""").fetchall()
            actual = {item["position_id"]: item["version"] for item in rows}
            if actual != normalized:
                raise ValueError("portfolio position snapshot does not match unified registry")
            if any(item["mark_time_ms"] <= 0 or item["mark_time_ms"] > now
                   or now - item["mark_time_ms"] > 5_000 for item in rows):
                raise ValueError("portfolio snapshot contains stale or missing position marks")
            db.execute("""INSERT INTO portfolio_risk_snapshot_attestations
                (snapshot_id,positions_hash,positions_json,created_at_ms) VALUES(?,?,?,?)""",
                (snapshot_id.strip(), digest, encoded, now))
        return {"snapshot_id": snapshot_id.strip(), "positions_hash": digest,
                "position_count": len(normalized), "created_at_ms": now}

    def list_open_intents(self, *, limit=100):
        """Return durable unfinished intents for restart/reconnect reconciliation.

        This is a read-only recovery view. It never resubmits an order or assumes
        that a missing fill callback means an exchange-side order was cancelled.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self.ledger._connect() as db:
            rows = db.execute(
                """SELECT i.intent_id,i.position_id,i.base_position_notional,
                          i.cumulative_notional,i.cumulative_quantity,
                          i.created_at_ms,i.updated_at_ms,
                          p.version,p.quantity,p.average_entry_price,p.mark_price,
                          p.stop_price,p.status
                   FROM portfolio_trend_pyramid_intents i
                   JOIN portfolio_risk_positions p USING(position_id)
                   WHERE i.status='open'
                   ORDER BY i.created_at_ms,i.intent_id LIMIT ?""",
                (limit,),
            ).fetchall()
            results = []
            for row in rows:
                item = dict(row)
                fills = db.execute(
                    """SELECT fill_id,event_id,quantity,price,fee_quote,
                              resulting_version,created_at_ms
                       FROM portfolio_trend_pyramid_fills
                       WHERE intent_id=? ORDER BY created_at_ms,fill_id""",
                    (row["intent_id"],),
                ).fetchall()
                item["fills"] = [dict(fill) for fill in fills]
                item["recovery_required"] = True
                item["automatic_order_resubmission"] = False
                item["trading_authorized"] = False
                results.append(item)
        return results

    def get_position(self, position_id):
        with self.ledger._connect() as db:
            row = db.execute("""SELECT p.*,s.add_count,s.base_notional,s.current_notional
                FROM portfolio_risk_positions p JOIN portfolio_trend_pyramid_state s
                USING(position_id) WHERE position_id=?""", (position_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["risk_position"] = json.loads(result.pop("risk_payload_json"))
        return result

    def _portfolio_account_values(self, db, *, now, target_position_id,
                                   target_mark, target_fee_quote, target_rate):
        """Derive conservative equity and buying power from the unified cash/position books."""
        cash_rows = db.execute(
            "SELECT currency,balance,reserved FROM portfolio_cash ORDER BY currency"
        ).fetchall()
        positions = db.execute(
            """SELECT position_id,quantity,average_entry_price,mark_price,mark_time_ms,
                      risk_payload_json
               FROM portfolio_risk_positions WHERE status='open' ORDER BY position_id"""
        ).fetchall()
        rates = {"USDT": 1.0, "USD": 1.0}
        for row in positions:
            risk = json.loads(row["risk_payload_json"])
            currency = risk["quote_currency"]
            rate = float(risk["quote_to_base_rate"])
            if currency != "USDT":
                fx_time = risk.get("fx_timestamp_ms")
                if (isinstance(fx_time, bool) or not isinstance(fx_time, int)
                        or fx_time > now or now - fx_time > 5_000
                        or not risk.get("fx_rate_fresh")):
                    raise ValueError("stale_or_missing_portfolio_fx_mark")
            rates[currency] = min(rates.get(currency, rate), rate)
        cash_base = 0.0
        pending_reserved_base = 0.0
        for row in cash_rows:
            currency = row["currency"]
            if currency not in rates:
                raise ValueError("missing_fx_for_portfolio_cash_currency")
            rate = rates[currency]
            balance = float(Decimal(row["balance"]))
            reserved = float(Decimal(row["reserved"]))
            mapped_rows = db.execute(
                """SELECT r.remaining
                   FROM portfolio_risk_position_reservations p
                   JOIN portfolio_risk_positions x USING(position_id)
                   JOIN portfolio_reservations r USING(reservation_id)
                   WHERE x.status='open' AND r.status='open' AND r.currency=?""",
                (currency,),
            ).fetchall()
            mapped_reserved = float(sum(
                (Decimal(row["remaining"]) for row in mapped_rows), Decimal("0")
            ))
            if mapped_reserved > reserved + 1e-8:
                raise ValueError("registered_position_reservations_exceed_cash_reserve")
            cash_base += balance * rate
            pending_reserved_base += max(0.0, reserved - mapped_reserved) * rate
        unrealized_pnl_base = 0.0
        for row in positions:
            risk = json.loads(row["risk_payload_json"])
            rate = float(risk["quote_to_base_rate"])
            mark = target_mark if row["position_id"] == target_position_id else float(row["mark_price"])
            if row["position_id"] != target_position_id and (
                row["mark_time_ms"] <= 0 or row["mark_time_ms"] > now
                or now - row["mark_time_ms"] > 5_000
            ):
                raise ValueError("stale_or_missing_portfolio_position_mark")
            direction = 1.0 if risk["side"] == "long" else -1.0
            unrealized_pnl_base += (
                (mark - float(row["average_entry_price"]))
                * float(row["quantity"]) * direction * rate
            )
        fee_base = target_fee_quote * target_rate
        equity = cash_base + unrealized_pnl_base
        buying_power = cash_base - pending_reserved_base - fee_base
        if not all(math.isfinite(value) for value in (equity, buying_power)):
            raise ValueError("portfolio_account_value_overflow")
        return {
            "equity_base": max(0.0, equity),
            "buying_power_base": max(0.0, buying_power),
            "cash_base": cash_base,
            "unrealized_pnl_base": unrealized_pnl_base,
            "unmapped_reserved_base": pending_reserved_base,
        }

    def apply_add_fill(self, *, position_id, intent_id, intent_complete,
                       event_id, fill_id, quantity, price,
                       mark_price, mark_time_ms, proposed_stop_price, fee_quote,
                       accrued_costs_quote, margin_increment_base,
                       account_equity_base, expected_version,
                       portfolio_snapshot_id, now_ms=None, db_connection=None):
        blocked = {"order_submission_enabled": False, "trading_authorized": False,
                   "paper_only": True}
        if not self.feature_enabled:
            return {"status": "blocked", "reason": "trend_pyramid_feature_disabled", **blocked}
        if not isinstance(portfolio_snapshot_id, str) or not portfolio_snapshot_id.strip():
            return {"status": "blocked", "reason": "portfolio_snapshot_missing", **blocked}
        for name, value in (("intent_id", intent_id), ("event_id", event_id), ("fill_id", fill_id)):
            if not isinstance(value, str) or not value.strip() or len(value) > 128:
                raise ValueError(f"{name} invalid")
        qty = _number(quantity, "quantity", positive=True)
        fill_price = _number(price, "price", positive=True)
        mark = _number(mark_price, "mark_price", positive=True)
        proposed_stop = _number(proposed_stop_price, "proposed_stop_price", positive=True)
        fee = _number(fee_quote, "fee_quote", nonnegative=True)
        fee_decimal = Decimal(str(fee))
        accrued = _number(accrued_costs_quote, "accrued_costs_quote", nonnegative=True)
        margin_increment = _number(margin_increment_base, "margin_increment_base", positive=True)
        equity = _number(account_equity_base, "account_equity_base", positive=True)
        if not isinstance(intent_complete, bool):
            raise ValueError("intent_complete must be boolean")
        if isinstance(expected_version, bool) or not isinstance(expected_version, int) or expected_version < 0:
            raise ValueError("expected_version invalid")
        now = self.clock_ms() if now_ms is None else now_ms
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("now_ms invalid")
        if (isinstance(mark_time_ms, bool) or not isinstance(mark_time_ms, int)
                or mark_time_ms <= 0 or mark_time_ms > now or now - mark_time_ms > 5_000):
            return {"status": "blocked", "reason": "stale_or_missing_mark_price", **blocked}
        payload = {
            "position_id": position_id, "intent_id": intent_id,
            "intent_complete": intent_complete, "event_id": event_id, "fill_id": fill_id,
            "quantity": qty, "price": fill_price, "mark_price": mark,
            "mark_time_ms": mark_time_ms, "proposed_stop_price": proposed_stop, "fee_quote": fee,
            "accrued_costs_quote": accrued, "margin_increment_base": margin_increment,
            "account_equity_base": equity, "expected_version": expected_version,
            "portfolio_snapshot_id": portfolio_snapshot_id,
        }
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if db_connection is not None and not db_connection.in_transaction:
            raise ValueError("external unified-ledger connection must already be in a transaction")
        transaction = self.ledger._transaction() if db_connection is None else nullcontext(db_connection)
        success_payload = None
        position_snapshot = None
        with transaction as db:
            duplicate = db.execute("""SELECT payload_hash FROM portfolio_trend_pyramid_fills
                WHERE event_id=? OR fill_id=?""", (event_id, fill_id)).fetchone()
            if duplicate:
                if duplicate["payload_hash"] == digest:
                    return {"status": "duplicate", "idempotent": True, **blocked}
                raise ValueError("conflicting duplicate pyramid fill")
            row = db.execute("""SELECT p.*,s.add_count,s.current_notional
                FROM portfolio_risk_positions p JOIN portfolio_trend_pyramid_state s
                USING(position_id) WHERE position_id=?""", (position_id,)).fetchone()
            if row is None or row["status"] != "open":
                raise ValueError("open unified risk position not found")
            if row["version"] != expected_version:
                return {"status": "blocked", "reason": "stale_unified_position_version", **blocked}
            snapshot = db.execute("""SELECT positions_hash,positions_json,created_at_ms
                FROM portfolio_risk_snapshot_attestations WHERE snapshot_id=?""",
                (portfolio_snapshot_id,)).fetchone()
            if (snapshot is None or snapshot["created_at_ms"] > now
                    or now - snapshot["created_at_ms"] > 5_000):
                return {"status": "blocked", "reason": "portfolio_snapshot_stale_or_missing", **blocked}
            snapshot_positions = json.loads(snapshot["positions_json"])
            computed_snapshot_hash = hashlib.sha256(json.dumps(
                snapshot_positions, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
            if computed_snapshot_hash != snapshot["positions_hash"]:
                return {"status": "blocked", "reason": "portfolio_snapshot_integrity_failure", **blocked}
            current_rows = db.execute("""SELECT position_id,version FROM portfolio_risk_positions
                WHERE status='open' ORDER BY position_id""").fetchall()
            current_positions = {item["position_id"]: item["version"] for item in current_rows}
            if snapshot_positions != current_positions:
                return {"status": "blocked", "reason": "portfolio_snapshot_version_mismatch", **blocked}
            intent = db.execute(
                "SELECT * FROM portfolio_trend_pyramid_intents WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
            if intent is None:
                active_intent = db.execute("""SELECT intent_id FROM portfolio_trend_pyramid_intents
                    WHERE position_id=? AND status='open' LIMIT 1""", (position_id,)).fetchone()
                if active_intent is not None:
                    return {"status": "blocked", "reason": "another_pyramid_intent_is_open", **blocked}
                if row["add_count"] >= self.max_add_count:
                    return {"status": "blocked", "reason": "maximum_add_count_reached", **blocked}
                intent_base_notional = row["current_notional"]
                cumulative_notional = 0.0
                cumulative_quantity = 0.0
            else:
                if intent["position_id"] != position_id or intent["status"] != "open":
                    raise ValueError("pyramid intent is closed or belongs to another position")
                intent_base_notional = intent["base_position_notional"]
                cumulative_notional = intent["cumulative_notional"]
                cumulative_quantity = intent["cumulative_quantity"]
            risk = json.loads(row["risk_payload_json"])
            if risk["quote_currency"] != "USDT":
                fx_time = risk.get("fx_timestamp_ms")
                if (isinstance(fx_time, bool) or not isinstance(fx_time, int)
                        or fx_time > now or now - fx_time > 5_000 or not risk["fx_rate_fresh"]):
                    return {"status": "blocked", "reason": "stale_or_missing_fx_for_pyramid_add", **blocked}
            add_notional = qty * fill_price
            add_notional_base = add_notional * float(risk["quote_to_base_rate"])
            if cumulative_notional + add_notional_base > intent_base_notional * self.max_add_fraction + 1e-9:
                return {"status": "blocked", "reason": "add_size_exceeds_small_add_limit", **blocked}
            fee_currency = risk["quote_currency"]
            cash_balance, cash_reserved = self.ledger._cash_row(db, fee_currency)
            available = cash_balance - cash_reserved
            reservation = db.execute("""SELECT r.reservation_id,r.amount,r.remaining,r.status
                FROM portfolio_risk_position_reservations p
                JOIN portfolio_reservations r USING(reservation_id)
                WHERE p.position_id=?""", (position_id,)).fetchone()
            if reservation is None or reservation["status"] != "open":
                return {"status": "blocked", "reason": "margin_reservation_missing_or_closed", **blocked}
            margin_quote = Decimal(str(margin_increment)) / Decimal(str(risk["quote_to_base_rate"]))
            if fee_decimal + margin_quote > available:
                return {"status": "blocked", "reason": "insufficient_available_cash_for_margin_and_fee", **blocked}
            directional_move = mark - row["average_entry_price"] if risk["side"] == "long" else row["average_entry_price"] - mark
            if directional_move * row["quantity"] - fee - accrued <= 0:
                return {"status": "blocked", "reason": "position_must_have_positive_net_unrealized_pnl", **blocked}
            if risk["side"] == "long":
                if proposed_stop < row["stop_price"] or (intent is None and proposed_stop <= row["stop_price"]) or proposed_stop >= mark or fill_price <= proposed_stop:
                    return {"status": "blocked", "reason": "long_stop_must_tighten_and_remain_protective", **blocked}
            else:
                if proposed_stop > row["stop_price"] or (intent is None and proposed_stop >= row["stop_price"]) or proposed_stop <= mark or fill_price >= proposed_stop:
                    return {"status": "blocked", "reason": "short_stop_must_tighten_and_remain_protective", **blocked}
            new_qty = row["quantity"] + qty
            new_avg = (row["average_entry_price"] * row["quantity"] + fill_price * qty) / new_qty
            stop_risk = abs(new_avg - proposed_stop) * new_qty * float(risk["quote_to_base_rate"])
            if stop_risk > float(risk["stop_risk_base"]) + 1e-9:
                return {"status": "blocked", "reason": "combined_stop_risk_must_not_increase", **blocked}
            new_risk = dict(risk)
            new_risk["notional_base"] = max(
                float(risk["notional_base"]) + add_notional_base,
                new_qty * mark * float(risk["quote_to_base_rate"]),
            )
            new_risk["margin_required_base"] = float(risk["margin_required_base"]) + margin_increment
            new_risk["stop_risk_base"] = stop_risk
            minimum_margin_increment = (
                add_notional_base if risk["asset_class"] == "crypto" and risk["is_altcoin"]
                else add_notional_base / 3
            )
            if margin_increment + 1e-9 < minimum_margin_increment:
                return {"status": "blocked", "reason": "incremental_margin_below_leverage_cap", **blocked}
            risk_rows = db.execute("""SELECT position_id,risk_payload_json,quantity,
                    average_entry_price,mark_price,stop_price,mark_time_ms
                FROM portfolio_risk_positions
                WHERE status='open' AND position_id<>? ORDER BY position_id""", (position_id,)).fetchall()
            all_positions = []
            for item in risk_rows:
                other = json.loads(item["risk_payload_json"])
                if (item["mark_time_ms"] <= 0 or item["mark_time_ms"] > now
                        or now - item["mark_time_ms"] > 5_000):
                    return {"status": "blocked", "reason": "stale_or_missing_portfolio_position_mark", **blocked}
                other_rate = float(other["quote_to_base_rate"])
                if other["quote_currency"] != "USDT":
                    other_fx_time = other.get("fx_timestamp_ms")
                    if (isinstance(other_fx_time, bool) or not isinstance(other_fx_time, int)
                            or other_fx_time > now or now - other_fx_time > 5_000
                            or not other.get("fx_rate_fresh")):
                        return {"status": "blocked", "reason": "stale_or_missing_portfolio_fx_mark", **blocked}
                other["notional_base"] = max(
                    float(other["notional_base"]),
                    float(item["quantity"]) * float(item["mark_price"]) * other_rate,
                )
                other["stop_risk_base"] = max(
                    float(other["stop_risk_base"]),
                    abs(float(item["average_entry_price"]) - float(item["stop_price"]))
                    * float(item["quantity"]) * other_rate,
                )
                all_positions.append(other)
            all_positions.append(new_risk)
            all_positions.sort(key=lambda item: (item["asset_class"], item["symbol"], item["side"]))
            try:
                account_values = self._portfolio_account_values(
                    db, now=now, target_position_id=position_id,
                    target_mark=mark, target_fee_quote=float(fee_decimal),
                    target_rate=float(risk["quote_to_base_rate"]),
                )
            except ValueError as error:
                return {"status": "blocked", "reason": str(error), **blocked}
            effective_equity = min(equity, account_values["equity_base"])
            account_values["effective_equity_base"] = effective_equity
            account_values["caller_equity_cap_base"] = equity
            if effective_equity <= 0:
                return {"status": "blocked", "reason": "nonpositive_unified_portfolio_equity", **blocked}
            risk_result = self.risk_manager.evaluate(
                all_positions, effective_equity,
                available_buying_power_base=account_values["buying_power_base"],
            )
            risk_result["account_values"] = {
                **account_values, "effective_equity_base": effective_equity,
                "caller_equity_cap_base": equity,
            }
            if not risk_result["allowed"]:
                return {"status": "blocked", "reason": "unified_portfolio_risk_blocked",
                        "risk_result": risk_result, **blocked}
            risk_hash = hashlib.sha256(json.dumps(
                all_positions, sort_keys=True, separators=(",", ":")
            ).encode()).hexdigest()
            event_payload = dict(payload, risk_snapshot_hash=risk_hash,
                                 risk_result=risk_result, account_id=self.ledger.account_id,
                                 margin_reservation_id=reservation["reservation_id"],
                                 margin_quote=str(margin_quote))
            claimed = self.ledger._claim_event(db, event_id, "trend_pyramid_paper_fill", event_payload)
            if not claimed:
                existing = db.execute(
                    "SELECT payload_hash FROM portfolio_trend_pyramid_fills WHERE event_id=?",
                    (event_id,),
                ).fetchone()
                if existing and existing["payload_hash"] == digest:
                    return {"status": "duplicate", "idempotent": True, **blocked}
                raise ValueError("portfolio event id already used")
            db.execute("""INSERT INTO portfolio_pyramid_risk_audits
                (event_id,position_id,risk_snapshot_hash,risk_result_json,created_at_ms)
                VALUES(?,?,?,?,?)""",
                (event_id, position_id, risk_hash,
                 json.dumps(risk_result, sort_keys=True, separators=(",", ":")), now))
            if intent is None:
                db.execute("""INSERT INTO portfolio_trend_pyramid_intents
                    (intent_id,position_id,base_position_notional,cumulative_notional,
                     cumulative_quantity,status,created_at_ms,updated_at_ms)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (intent_id, position_id, intent_base_notional, cumulative_notional + add_notional_base,
                     cumulative_quantity + qty, "completed" if intent_complete else "open", now, now))
            else:
                db.execute("""UPDATE portfolio_trend_pyramid_intents SET
                    cumulative_notional=cumulative_notional+?,
                    cumulative_quantity=cumulative_quantity+?,
                    status=?,updated_at_ms=? WHERE intent_id=? AND status='open'""",
                    (add_notional_base, qty, "completed" if intent_complete else "open", now, intent_id))
            db.execute("""INSERT INTO portfolio_trend_pyramid_fills
                (fill_id,event_id,position_id,intent_id,payload_hash,quantity,price,fee_quote,
                 resulting_version,created_at_ms) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (fill_id, event_id, position_id, intent_id, digest, qty, fill_price, fee,
                 expected_version + 1, now))
            db.execute("""UPDATE portfolio_risk_positions SET risk_payload_json=?,
                quantity=?,average_entry_price=?,mark_price=?,mark_time_ms=?,stop_price=?,version=version+1,
                updated_at_ms=? WHERE position_id=? AND version=?""",
                (json.dumps(new_risk, sort_keys=True, separators=(",", ":")),
                 new_qty, new_avg, mark, mark_time_ms, proposed_stop, now, position_id, expected_version))
            db.execute("""UPDATE portfolio_trend_pyramid_state SET
                add_count=add_count+?,current_notional=current_notional+? WHERE position_id=?""",
                (1 if intent is None else 0, add_notional_base, position_id))
            db.execute("""UPDATE portfolio_reservations SET amount=?,remaining=?
                WHERE reservation_id=? AND status='open'""",
                (str(Decimal(reservation["amount"]) + margin_quote),
                 str(Decimal(reservation["remaining"]) + margin_quote),
                 reservation["reservation_id"]))
            self.ledger._write_cash(
                db, fee_currency, cash_balance - fee_decimal,
                cash_reserved + margin_quote,
            )
            success_payload = {
                "risk_result": risk_result, "risk_snapshot_hash": risk_hash,
                "portfolio_account_values": account_values,
            }
            position_row = db.execute(
                """SELECT p.*,s.add_count,s.base_notional,s.current_notional
                   FROM portfolio_risk_positions p
                   JOIN portfolio_trend_pyramid_state s USING(position_id)
                   WHERE position_id=?""",
                (position_id,),
            ).fetchone()
            position_snapshot = dict(position_row) if position_row else None
            if position_snapshot is not None:
                position_snapshot["risk_position"] = json.loads(
                    position_snapshot.pop("risk_payload_json")
                )
        return {"status": "success", "idempotent": False,
                "position": position_snapshot, **success_payload,
                "order_submission_enabled": False, "trading_authorized": False,
                "paper_only": True}
