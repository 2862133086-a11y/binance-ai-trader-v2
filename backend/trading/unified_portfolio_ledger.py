"""Single-account multi-currency paper portfolio cash ledger.

This is a paper-only accounting primitive. It never connects to a broker or
submits orders. Crypto/equity execution integration is intentionally separate.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from backend.security.sqlite_filesystem import assert_local_sqlite_filesystem


_CURRENCY = re.compile(r"^[A-Z]{3,10}$")
_ASSET_CLASSES = {"crypto", "us_equity_perp"}


def _decimal(value: Any, field: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError(f"{field} must be a decimal string, integer or Decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a finite decimal") from None
    if not result.is_finite():
        raise ValueError(f"{field} must be a finite decimal")
    if positive and result <= 0:
        raise ValueError(f"{field} must be greater than zero")
    if nonnegative and result < 0:
        raise ValueError(f"{field} cannot be negative")
    return result


def _currency(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _CURRENCY.fullmatch(value):
        raise ValueError(f"{field} must be an uppercase currency code")
    return value


def _event_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("event_id must be a non-empty string of at most 128 chars")
    return value.strip()


def _optional_reference(value: Any, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError(f"{field} must be a non-empty string of at most 128 chars")
    return value.strip()


class LegacyPortfolioSchemaError(RuntimeError):
    """An unversioned or unsupported on-disk ledger schema needs explicit migration."""


class UnifiedPaperPortfolioLedger:
    """One account identity, currency cash sub-ledgers and atomic reservations."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        account_id: str = "paper-main",
        initial_usdt: str | int | Decimal = "200",
        clock_ms=None,
    ):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a valid path")
        if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 128:
            raise ValueError("account_id is invalid")
        initial = _decimal(initial_usdt, "initial_usdt", positive=True)
        if initial != Decimal("200"):
            raise ValueError("the configured initial simulated capital must remain 200 USDT")
        self.database_path = str(database_path)
        if self.database_path != ":memory:":
            Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        assert_local_sqlite_filesystem(self.database_path)
        self.account_id = account_id.strip()
        self._clock_ms = clock_ms or (lambda: int(time.time() * 1000))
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

    @contextmanager
    def _transaction(self):
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise

    def _initialize(self):
        with self._connect() as db:
            existing_tables = {
                row["name"]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            has_schema_meta = "portfolio_schema_meta" in existing_tables
            if not has_schema_meta and existing_tables:
                names = ", ".join(sorted(existing_tables))
                raise LegacyPortfolioSchemaError(
                    "unversioned portfolio database detected; explicit migration required "
                    f"before initialization (existing tables: {names})"
                )
            if has_schema_meta:
                meta_columns = {
                    row["name"]
                    for row in db.execute("PRAGMA table_info(portfolio_schema_meta)").fetchall()
                }
                if not {"singleton", "schema_version"}.issubset(meta_columns):
                    raise LegacyPortfolioSchemaError(
                        "portfolio schema metadata table is incompatible"
                    )
                meta = db.execute(
                    "SELECT schema_version FROM portfolio_schema_meta WHERE singleton=1"
                ).fetchone()
                if meta is None or meta["schema_version"] != 1:
                    raise LegacyPortfolioSchemaError(
                        "portfolio schema version is missing or unsupported"
                    )
                required_columns = {
                    "portfolio_identity": {
                        "singleton", "account_id", "created_at_ms",
                    },
                    "portfolio_cash": {"currency", "balance", "reserved"},
                    "portfolio_reservations": {
                        "reservation_id", "asset_class", "currency", "amount",
                        "remaining", "status", "created_at_ms",
                    },
                    "portfolio_arbitrage_pairs": {
                        "pair_id", "reservation_id", "symbol", "max_leg_mismatch",
                        "spot_filled", "perpetual_filled", "status",
                        "created_at_ms", "updated_at_ms",
                    },
                    "portfolio_arbitrage_pair_metadata": {
                        "pair_id", "event_id", "strategy_direction", "spot_side",
                        "perpetual_side", "created_at_ms",
                    },
                    "portfolio_events": {
                        "event_id", "event_type", "payload_hash", "payload_json",
                        "created_at_ms",
                    },
                    "portfolio_fills": {
                        "fill_id", "event_id", "payload_hash", "reservation_id",
                        "created_at_ms",
                    },
                    "portfolio_arbitrage_leg_fill_details": {
                        "fill_id", "pair_id", "leg", "quantity", "average_price",
                        "notional", "event_id", "created_at_ms",
                    },
                    "portfolio_arbitrage_closures_v2": {
                        "pair_id", "event_id", "spot_closed_quantity",
                        "perpetual_closed_quantity", "cash_flows_json", "created_at_ms",
                    },
                }
                missing_tables = set(required_columns) - existing_tables
                if missing_tables:
                    raise LegacyPortfolioSchemaError(
                        "versioned portfolio database is incomplete; explicit migration "
                        f"required (missing tables: {', '.join(sorted(missing_tables))})"
                    )
                malformed_tables = []
                for table_name, expected_columns in required_columns.items():
                    actual_columns = {
                        row["name"]
                        for row in db.execute(
                            f"PRAGMA table_info({table_name})"
                        ).fetchall()
                    }
                    missing_columns = expected_columns - actual_columns
                    if missing_columns:
                        malformed_tables.append(
                            f"{table_name} missing columns: {', '.join(sorted(missing_columns))}"
                        )
                if malformed_tables:
                    raise LegacyPortfolioSchemaError(
                        "versioned portfolio database has incompatible tables; explicit "
                        f"migration required ({'; '.join(malformed_tables)})"
                    )
            if self.database_path != ":memory:":
                for attempt in range(20):
                    try:
                        db.execute("PRAGMA journal_mode=WAL")
                        break
                    except sqlite3.OperationalError as error:
                        if "locked" not in str(error).lower() or attempt == 19:
                            raise
                        time.sleep(min(0.025 * (attempt + 1), 0.25))
            db.executescript("""
                CREATE TABLE IF NOT EXISTS portfolio_schema_meta (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    schema_version INTEGER NOT NULL CHECK(schema_version=1)
                );
                CREATE TABLE IF NOT EXISTS portfolio_identity (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    account_id TEXT NOT NULL UNIQUE,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_cash (
                    currency TEXT PRIMARY KEY,
                    balance TEXT NOT NULL,
                    reserved TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    asset_class TEXT NOT NULL CHECK(asset_class IN ('crypto','us_equity','us_equity_perp')),
                    currency TEXT NOT NULL,
                    amount TEXT NOT NULL,
                    remaining TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open','released','consumed')),
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_arbitrage_pairs (
                    pair_id TEXT PRIMARY KEY,
                    reservation_id TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    max_leg_mismatch TEXT NOT NULL,
                    spot_filled TEXT NOT NULL DEFAULT '0',
                    perpetual_filled TEXT NOT NULL DEFAULT '0',
                    status TEXT NOT NULL CHECK(status IN ('opening','balanced','imbalanced','closed','cancelled')),
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_arbitrage_pair_metadata (
                    pair_id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    strategy_direction TEXT NOT NULL CHECK(strategy_direction IN ('spot_long_perpetual_short','spot_short_perpetual_long')),
                    spot_side TEXT NOT NULL CHECK(spot_side IN ('BUY','SELL')),
                    perpetual_side TEXT NOT NULL CHECK(perpetual_side IN ('BUY','SELL')),
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_pair_metadata_no_update
                BEFORE UPDATE ON portfolio_arbitrage_pair_metadata BEGIN
                    SELECT RAISE(ABORT, 'arbitrage pair metadata is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_pair_metadata_no_delete
                BEFORE DELETE ON portfolio_arbitrage_pair_metadata BEGIN
                    SELECT RAISE(ABORT, 'arbitrage pair metadata is immutable');
                END;
                CREATE TABLE IF NOT EXISTS portfolio_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_fills (
                    fill_id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    payload_hash TEXT NOT NULL,
                    reservation_id TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS portfolio_arbitrage_leg_fill_details (
                    fill_id TEXT PRIMARY KEY,
                    pair_id TEXT NOT NULL,
                    leg TEXT NOT NULL CHECK(leg IN ('spot','perpetual')),
                    quantity TEXT NOT NULL,
                    average_price TEXT NOT NULL,
                    notional TEXT NOT NULL,
                    event_id TEXT NOT NULL UNIQUE,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_leg_fill_details_no_update
                BEFORE UPDATE ON portfolio_arbitrage_leg_fill_details BEGIN
                    SELECT RAISE(ABORT, 'arbitrage fill details are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_leg_fill_details_no_delete
                BEFORE DELETE ON portfolio_arbitrage_leg_fill_details BEGIN
                    SELECT RAISE(ABORT, 'arbitrage fill details are immutable');
                END;
                CREATE TABLE IF NOT EXISTS portfolio_arbitrage_closures_v2 (
                    pair_id TEXT PRIMARY KEY,
                    event_id TEXT NOT NULL UNIQUE,
                    spot_closed_quantity TEXT NOT NULL,
                    perpetual_closed_quantity TEXT NOT NULL,
                    cash_flows_json TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_closures_v2_no_update
                BEFORE UPDATE ON portfolio_arbitrage_closures_v2 BEGIN
                    SELECT RAISE(ABORT, 'arbitrage closure records are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_arbitrage_closures_v2_no_delete
                BEFORE DELETE ON portfolio_arbitrage_closures_v2 BEGIN
                    SELECT RAISE(ABORT, 'arbitrage closure records are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_events_no_update
                BEFORE UPDATE ON portfolio_events BEGIN
                    SELECT RAISE(ABORT, 'portfolio events are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS portfolio_events_no_delete
                BEFORE DELETE ON portfolio_events BEGIN
                    SELECT RAISE(ABORT, 'portfolio events are immutable');
                END;
            """)
        with self._transaction() as db:
            identity = db.execute(
                "SELECT account_id FROM portfolio_identity WHERE singleton=1"
            ).fetchone()
            if identity is None:
                db.execute(
                    "INSERT INTO portfolio_identity(singleton,account_id,created_at_ms) VALUES(1,?,?)",
                    (self.account_id, self._now()),
                )
                db.execute(
                    "INSERT INTO portfolio_cash(currency,balance,reserved) VALUES('USDT','200','0')"
                )
            elif identity["account_id"] != self.account_id:
                raise ValueError("database already belongs to a different unified account")
            db.execute(
                "INSERT OR IGNORE INTO portfolio_schema_meta(singleton,schema_version) VALUES(1,1)"
            )
            schema = db.execute(
                "SELECT schema_version FROM portfolio_schema_meta WHERE singleton=1"
            ).fetchone()
            if schema is None or schema["schema_version"] != 1:
                raise LegacyPortfolioSchemaError(
                    "portfolio schema version is missing or unsupported"
                )

    def _now(self) -> int:
        value = self._clock_ms()
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("clock_ms must return a positive integer")
        return value

    @staticmethod
    def _payload_hash(payload: dict) -> tuple[str, str]:
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest(), encoded

    def _existing_event_matches(self, db, event_id: str, payload: dict) -> bool:
        digest, _ = self._payload_hash(payload)
        existing = db.execute(
            "SELECT payload_hash FROM portfolio_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if existing is None:
            return False
        if existing["payload_hash"] != digest:
            raise ValueError("event_id was already used with a different payload")
        return True

    def _claim_event(
        self, db, event_id: str, event_type: str, payload: dict,
        *, audit_payload: dict | None = None,
    ) -> bool:
        digest, _ = self._payload_hash(payload)
        _, encoded = self._payload_hash(payload if audit_payload is None else audit_payload)
        existing = db.execute(
            "SELECT payload_hash FROM portfolio_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if existing is not None:
            if existing["payload_hash"] != digest:
                raise ValueError("event_id was already used with a different payload")
            return False
        db.execute(
            "INSERT INTO portfolio_events(event_id,event_type,payload_hash,payload_json,created_at_ms) VALUES(?,?,?,?,?)",
            (event_id, event_type, digest, encoded, self._now()),
        )
        return True

    @staticmethod
    def _cash_row(db, currency: str):
        row = db.execute(
            "SELECT balance,reserved FROM portfolio_cash WHERE currency=?", (currency,)
        ).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO portfolio_cash(currency,balance,reserved) VALUES(?,?,?)",
                (currency, "0", "0"),
            )
            return Decimal("0"), Decimal("0")
        return Decimal(row["balance"]), Decimal(row["reserved"])

    @staticmethod
    def _write_cash(db, currency: str, balance: Decimal, reserved: Decimal):
        if balance < 0 or reserved < 0 or reserved > balance:
            raise ValueError("cash ledger invariant violated")
        db.execute(
            "INSERT INTO portfolio_cash(currency,balance,reserved) VALUES(?,?,?) "
            "ON CONFLICT(currency) DO UPDATE SET balance=excluded.balance,reserved=excluded.reserved",
            (currency, str(balance), str(reserved)),
        )

    def list_open_arbitrage_pairs(self, *, limit: int = 100) -> list[dict]:
        """List non-terminal paired-leg intents for deterministic restart recovery."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._connect() as db:
            rows = db.execute(
                "SELECT pair_id FROM portfolio_arbitrage_pairs "
                "WHERE status IN ('opening','balanced','imbalanced') "
                "ORDER BY created_at_ms,pair_id LIMIT ?",
                (limit,),
            ).fetchall()
        # Reuse the account-scoped detail reader so each item includes its
        # reservation and immutable fill references in a consistent shape.
        return [self.get_arbitrage_pair(row["pair_id"]) for row in rows]

    def get_arbitrage_pair(self, pair_id: str) -> dict:
        """Read the durable paired-leg state for restart reconciliation."""
        if not isinstance(pair_id, str) or not pair_id.strip() or len(pair_id.strip()) > 128:
            raise ValueError("pair_id is invalid")
        with self._connect() as db:
            row = db.execute(
                "SELECT pair_id,reservation_id,symbol,max_leg_mismatch,spot_filled,"
                "perpetual_filled,status,created_at_ms,updated_at_ms "
                "FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id.strip(),),
            ).fetchone()
            if row is None:
                raise ValueError("arbitrage pair does not exist")
            reservation = db.execute(
                "SELECT currency,amount,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (row["reservation_id"],),
            ).fetchone()
            pair_metadata = db.execute(
                "SELECT event_id,strategy_direction,spot_side,perpetual_side,created_at_ms "
                "FROM portfolio_arbitrage_pair_metadata WHERE pair_id=?",
                (pair_id.strip(),),
            ).fetchone()
            fills = db.execute(
                "SELECT fill_id,event_id,created_at_ms FROM portfolio_fills "
                "WHERE reservation_id=? ORDER BY created_at_ms,fill_id",
                (row["reservation_id"],),
            ).fetchall()
            fill_details = db.execute(
                "SELECT fill_id,leg,quantity,average_price,notional,event_id,created_at_ms "
                "FROM portfolio_arbitrage_leg_fill_details WHERE pair_id=? "
                "ORDER BY created_at_ms,fill_id",
                (pair_id.strip(),),
            ).fetchall()
            closure = db.execute(
                "SELECT event_id,spot_closed_quantity,perpetual_closed_quantity,"
                "cash_flows_json,created_at_ms FROM portfolio_arbitrage_closures_v2 WHERE pair_id=?",
                (pair_id.strip(),),
            ).fetchone()
            closure_data = dict(closure) if closure is not None else None
            if closure_data is not None:
                try:
                    closure_data["cash_flows"] = json.loads(closure_data.pop("cash_flows_json"))
                except (TypeError, json.JSONDecodeError):
                    raise ValueError("arbitrage closure record is invalid") from None
            return {
                **dict(row),
                "reservation": dict(reservation) if reservation is not None else None,
                "pair_metadata": dict(pair_metadata) if pair_metadata is not None else None,
                "fills": [dict(fill) for fill in fills],
                "fill_details": [dict(fill) for fill in fill_details],
                "closure": closure_data,
                "paper_only": True,
            }

    def get_event(self, event_id: str) -> dict:
        """Return one immutable cash/order audit event for reconciliation."""
        event_id = _event_id(event_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT event_id,event_type,payload_hash,payload_json,created_at_ms "
                "FROM portfolio_events WHERE event_id=?",
                (event_id,),
            ).fetchone()
        if row is None:
            raise ValueError("portfolio event does not exist")
        result = dict(row)
        try:
            result["payload"] = json.loads(result.pop("payload_json"))
        except (TypeError, json.JSONDecodeError):
            raise ValueError("portfolio event payload is invalid") from None
        result["paper_only"] = True
        return result

    def audit_paper_references(
        self, paper_order_store, *, account_key: str, limit: int = 5000,
    ) -> dict:
        """Read-only cross-store audit for cash-flow order/position references.

        The paper order store remains a separate SQLite database. This method
        deliberately reports a reconciliation snapshot rather than claiming
        cross-database atomicity.
        """
        if not isinstance(account_key, str) or not account_key.strip() or len(account_key.strip()) > 128:
            raise ValueError("account_key must be 1 to 128 characters")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        required = ("get_order_for_account", "load_account_snapshot")
        if any(not callable(getattr(paper_order_store, name, None)) for name in required):
            raise ValueError("paper_order_store lacks account-scoped read methods")

        issues = []
        integration_issues = []
        store_path = getattr(paper_order_store, "database_path", None)
        same_database_file = (
            isinstance(store_path, (str, Path))
            and str(store_path) != ":memory:"
            and self.database_path != ":memory:"
            and os.path.realpath(str(store_path)) == os.path.realpath(self.database_path)
        )
        if not same_database_file:
            integration_issues.append({
                "code": "paper_and_portfolio_ledgers_use_different_database_files",
                "reference": account_key.strip(),
            })
        account_identity_matches = self.account_id == account_key.strip()
        if not account_identity_matches:
            integration_issues.append({
                "code": "paper_and_portfolio_account_identity_mismatch",
                "reference": account_key.strip(),
            })
        # A read-only reference audit is not a transaction coordinator. Even
        # when both stores point at the same SQLite file, ordinary paper fills
        # do not yet update the unified strategy-position registry in their
        # account/order transaction. Keep entry permission closed until that
        # write path is integrated and independently tested.
        atomic_position_integration = False
        integration_issues.append({
            "code": "atomic_strategy_position_integration_missing",
            "reference": account_key.strip(),
        })
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id,payload_json FROM portfolio_events "
                "WHERE event_type IN ('cash_flow','cash_flow_reserved') ORDER BY created_at_ms,event_id LIMIT ?",
                (limit,),
            ).fetchall()
        try:
            account_snapshot = paper_order_store.load_account_snapshot(account_key.strip())
        except Exception as error:
            account_snapshot = None
            issues.append({
                "code": "paper_account_snapshot_unavailable",
                "reference": type(error).__name__,
            })
        if account_snapshot is None and not any(
            issue["code"] == "paper_account_snapshot_unavailable" for issue in issues
        ):
            issues.append({
                "code": "paper_account_snapshot_missing",
                "reference": account_key.strip(),
            })

        known_positions = set()
        if isinstance(account_snapshot, dict):
            state = account_snapshot.get("state")
            if not isinstance(state, dict):
                issues.append({
                    "code": "paper_account_snapshot_invalid",
                    "reference": account_key.strip(),
                })
            else:
                active = state.get("position")
                if isinstance(active, dict) and isinstance(active.get("position_id"), str):
                    known_positions.add(active["position_id"])
                history = state.get("history", [])
                if not isinstance(history, list):
                    issues.append({
                        "code": "paper_account_history_invalid",
                        "reference": account_key.strip(),
                    })
                else:
                    for item in history:
                        if isinstance(item, dict) and isinstance(item.get("position_id"), str):
                            known_positions.add(item["position_id"])

        checked = 0
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
                if not isinstance(payload, dict):
                    raise ValueError("cash flow payload must be an object")
            except (TypeError, ValueError, json.JSONDecodeError):
                issues.append({
                    "code": "cash_flow_event_payload_invalid",
                    "reference": row["event_id"],
                })
                continue
            checked += 1
            order_id = payload.get("order_id")
            if order_id is not None:
                try:
                    order = paper_order_store.get_order_for_account(account_key.strip(), order_id)
                except Exception:
                    order = None
                if order is None:
                    issues.append({
                        "code": "cash_flow_order_reference_missing",
                        "reference": row["event_id"],
                        "order_id": order_id,
                    })
            position_id = payload.get("position_id")
            if position_id is not None and position_id not in known_positions:
                issues.append({
                    "code": "cash_flow_position_reference_missing",
                    "reference": row["event_id"],
                    "position_id": position_id,
                })

        return {
            "status": "healthy" if not issues else "reconciliation_required",
            "account_key": account_key.strip(),
            "cash_flow_events_checked": checked,
            "issue_count": len(issues),
            "issues": issues,
            "read_only": True,
            "same_database_file": same_database_file,
            "account_identity_matches": account_identity_matches,
            "atomic_strategy_position_integration": atomic_position_integration,
            "integration_issues": integration_issues,
            "cross_database_atomicity": False,
            "paper_only": True,
            "new_entries_allowed": not issues and not integration_issues,
        }

    def snapshot(self) -> dict:
        with self._connect() as db:
            identity = db.execute(
                "SELECT account_id FROM portfolio_identity WHERE singleton=1"
            ).fetchone()
            cash_rows = db.execute(
                "SELECT currency,balance,reserved FROM portfolio_cash ORDER BY currency"
            ).fetchall()
            reservations = db.execute(
                "SELECT reservation_id,asset_class,currency,amount,remaining,status "
                "FROM portfolio_reservations ORDER BY created_at_ms,reservation_id"
            ).fetchall()
            return {
                "account_id": identity["account_id"],
                "cash": {
                    row["currency"]: {
                        "balance": row["balance"],
                        "reserved": row["reserved"],
                        "available": str(Decimal(row["balance"]) - Decimal(row["reserved"])),
                    }
                    for row in cash_rows
                },
                "reservations": [dict(row) for row in reservations],
                "paper_only": True,
            }

    def convert_fx(
        self,
        event_id: str,
        *,
        from_currency: str,
        to_currency: str,
        debit_amount: str | int | Decimal,
        rate: str | int | Decimal,
        fee_amount: str | int | Decimal = "0",
        quote_source: str,
        quote_timestamp_ms: int,
        executed_at_ms: int | None = None,
        max_quote_age_ms: int = 30_000,
    ) -> dict:
        event_id = _event_id(event_id)
        source = _currency(from_currency, "from_currency")
        target = _currency(to_currency, "to_currency")
        debit = _decimal(debit_amount, "debit_amount", positive=True)
        fx_rate = _decimal(rate, "rate", positive=True)
        fee = _decimal(fee_amount, "fee_amount", nonnegative=True)
        if source == target:
            raise ValueError("FX conversion currencies must differ")
        if not isinstance(quote_source, str) or not quote_source.strip() or len(quote_source) > 128:
            raise ValueError("quote_source is invalid")
        executed = self._now() if executed_at_ms is None else executed_at_ms
        for label, value in (("quote_timestamp_ms", quote_timestamp_ms), ("executed_at_ms", executed)):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{label} must be a positive integer")
        if isinstance(max_quote_age_ms, bool) or not isinstance(max_quote_age_ms, int) or not 1 <= max_quote_age_ms <= 300_000:
            raise ValueError("max_quote_age_ms must be between 1 and 300000")
        credit = debit * fx_rate - fee
        if credit <= 0:
            raise ValueError("FX conversion credit must be positive")
        with self._transaction() as db:
            source_balance, source_reserved = self._cash_row(db, source)
            target_balance, target_reserved = self._cash_row(db, target)
            request_payload = {
                "from_currency": source, "to_currency": target,
                "debit_amount": str(debit), "rate": str(fx_rate),
                "fee_amount": str(fee), "quote_source": quote_source.strip(),
                "quote_timestamp_ms": quote_timestamp_ms,
            }
            payload = {
                **request_payload, "executed_at_ms": executed,
                "credit_amount": str(credit),
                "source_balance_after": str(source_balance - debit),
                "target_balance_after": str(target_balance + credit),
            }
            if not self._claim_event(
                db, event_id, "fx_conversion", request_payload,
                audit_payload=payload,
            ):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            if quote_timestamp_ms > executed or executed - quote_timestamp_ms > max_quote_age_ms:
                raise ValueError("FX quote is future-dated or stale")
            if debit > source_balance - source_reserved:
                raise ValueError("insufficient available cash for FX conversion")
            self._write_cash(db, source, source_balance - debit, source_reserved)
            self._write_cash(db, target, target_balance + credit, target_reserved)
        return {"status": "applied", "event_id": event_id, **payload, "paper_only": True}

    def reserve_cash(
        self,
        event_id: str,
        *,
        reservation_id: str,
        asset_class: str,
        currency: str,
        amount: str | int | Decimal,
    ) -> dict:
        event_id = _event_id(event_id)
        if not isinstance(reservation_id, str) or not reservation_id.strip() or len(reservation_id) > 128:
            raise ValueError("reservation_id is invalid")
        reservation_id = reservation_id.strip()
        if asset_class not in _ASSET_CLASSES:
            raise ValueError("asset_class must be crypto or us_equity_perp")
        currency = _currency(currency, "currency")
        value = _decimal(amount, "amount", positive=True)
        payload = {
            "reservation_id": reservation_id, "asset_class": asset_class,
            "currency": currency, "amount": str(value),
        }
        with self._transaction() as db:
            if not self._claim_event(db, event_id, "cash_reservation", payload):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            if db.execute(
                "SELECT 1 FROM portfolio_reservations WHERE reservation_id=?", (reservation_id,)
            ).fetchone():
                raise ValueError("reservation_id already exists")
            balance, reserved = self._cash_row(db, currency)
            if value > balance - reserved:
                raise ValueError("insufficient available cash")
            self._write_cash(db, currency, balance, reserved + value)
            db.execute(
                "INSERT INTO portfolio_reservations VALUES(?,?,?,?,?,?,?)",
                (reservation_id, asset_class, currency, str(value), str(value), "open", self._now()),
            )
        return {"status": "reserved", "event_id": event_id, **payload, "paper_only": True}

    def consume_reserved_cash(
        self,
        event_id: str,
        *,
        reservation_id: str,
        amount: str | int | Decimal,
        fill_id: str,
    ) -> dict:
        """Settle a simulated fill from a reservation, atomically and idempotently."""
        event_id = _event_id(event_id)
        if not isinstance(reservation_id, str) or not reservation_id.strip() or len(reservation_id) > 128:
            raise ValueError("reservation_id is invalid")
        if not isinstance(fill_id, str) or not fill_id.strip() or len(fill_id) > 128:
            raise ValueError("fill_id is invalid")
        reservation_id = reservation_id.strip()
        fill_id = fill_id.strip()
        value = _decimal(amount, "amount", positive=True)
        request_payload = {
            "reservation_id": reservation_id,
            "amount": str(value),
            "fill_id": fill_id,
        }
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, request_payload):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            row = db.execute(
                "SELECT asset_class,currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                raise ValueError("reservation does not exist")
            fill_hash, _ = self._payload_hash(request_payload)
            prior_fill = db.execute(
                "SELECT payload_hash FROM portfolio_fills WHERE fill_id=?", (fill_id,)
            ).fetchone()
            if prior_fill is not None:
                if prior_fill["payload_hash"] != fill_hash:
                    raise ValueError("fill_id was already used with a different payload")
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            remaining = Decimal(row["remaining"])
            if row["status"] != "open" or value > remaining:
                raise ValueError("reservation is not open or fill exceeds remaining amount")
            payload = {
                **request_payload,
                "asset_class": row["asset_class"],
                "currency": row["currency"],
            }
            if not self._claim_event(
                db, event_id, "cash_consumption", request_payload, audit_payload=payload,
            ):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            db.execute(
                "INSERT INTO portfolio_fills(fill_id,event_id,payload_hash,reservation_id,created_at_ms) VALUES(?,?,?,?,?)",
                (fill_id, event_id, fill_hash, reservation_id, self._now()),
            )
            balance, reserved = self._cash_row(db, row["currency"])
            if value > reserved or value > balance:
                raise ValueError("reserved cash invariant violated")
            new_remaining = remaining - value
            self._write_cash(db, row["currency"], balance - value, reserved - value)
            db.execute(
                "UPDATE portfolio_reservations SET remaining=?,status=? WHERE reservation_id=?",
                (str(new_remaining), "consumed" if new_remaining == 0 else "open", reservation_id),
            )
        return {"status": "consumed", "event_id": event_id, **payload, "paper_only": True}


    def reserve_arbitrage_pair(
        self,
        reservation_event_id: str,
        pair_event_id: str,
        *,
        reservation_id: str,
        pair_id: str,
        symbol: str,
        amount: str | int | Decimal,
        currency: str = "USDT",
        max_leg_mismatch: str | int | Decimal = "0.01",
    ) -> dict:
        """Atomically reserve shared cash and persist its paired-leg intent."""
        reservation_event_id = _event_id(reservation_event_id)
        pair_event_id = _event_id(pair_event_id)
        if reservation_event_id == pair_event_id:
            raise ValueError("reservation and pair event IDs must be distinct")
        for field, value in (("reservation_id", reservation_id), ("pair_id", pair_id), ("symbol", symbol)):
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
                raise ValueError(f"{field} is invalid")
        reservation_id = reservation_id.strip()
        pair_id = pair_id.strip()
        symbol = symbol.strip().upper()
        currency = _currency(currency, "currency")
        value = _decimal(amount, "amount", positive=True)
        mismatch = _decimal(max_leg_mismatch, "max_leg_mismatch", nonnegative=True)
        if mismatch > Decimal("0.05"):
            raise ValueError("max_leg_mismatch cannot exceed 5%")
        reservation_payload = {
            "reservation_id": reservation_id, "asset_class": "crypto",
            "currency": currency, "amount": str(value),
        }
        pair_payload = {
            "pair_id": pair_id, "reservation_id": reservation_id,
            "symbol": symbol, "max_leg_mismatch": str(mismatch),
        }
        with self._transaction() as db:
            reservation_replay = self._existing_event_matches(
                db, reservation_event_id, reservation_payload,
            )
            pair_replay = self._existing_event_matches(db, pair_event_id, pair_payload)
            if reservation_replay or pair_replay:
                if reservation_replay and pair_replay:
                    pair = db.execute(
                        "SELECT reservation_id FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                        (pair_id,),
                    ).fetchone()
                    reservation = db.execute(
                        "SELECT currency,amount,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                        (reservation_id,),
                    ).fetchone()
                    if (
                        pair is not None
                        and pair["reservation_id"] == reservation_id
                        and reservation is not None
                        and reservation["currency"] == currency
                        and Decimal(reservation["amount"]) == value
                    ):
                        return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
                raise ValueError("partial arbitrage reservation replay requires reconciliation")
            if db.execute(
                "SELECT 1 FROM portfolio_reservations WHERE reservation_id=?", (reservation_id,)
            ).fetchone():
                raise ValueError("reservation_id already exists")
            if db.execute(
                "SELECT 1 FROM portfolio_arbitrage_pairs WHERE pair_id=?", (pair_id,)
            ).fetchone():
                raise ValueError("pair_id already exists")
            balance, reserved = self._cash_row(db, currency)
            if value > balance - reserved:
                raise ValueError("insufficient available cash")
            self._claim_event(db, reservation_event_id, "cash_reservation", reservation_payload)
            self._claim_event(db, pair_event_id, "arbitrage_pair_created", pair_payload)
            self._write_cash(db, currency, balance, reserved + value)
            now = self._now()
            db.execute(
                "INSERT INTO portfolio_reservations VALUES(?,?,?,?,?,?,?)",
                (reservation_id, "crypto", currency, str(value), str(value), "open", now),
            )
            db.execute(
                "INSERT INTO portfolio_arbitrage_pairs(pair_id,reservation_id,symbol,max_leg_mismatch,status,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?)",
                (pair_id, reservation_id, symbol, str(mismatch), "opening", now, now),
            )
        return {
            "status": "opening", "pair_id": pair_id,
            "reservation_id": reservation_id, "reserved_amount": str(value),
            "currency": currency, "paper_only": True,
        }

    def create_arbitrage_pair(
        self,
        event_id: str,
        *,
        pair_id: str,
        reservation_id: str,
        symbol: str,
        max_leg_mismatch: str | int | Decimal = "0.01",
    ) -> dict:
        """Create a durable paired-leg intent under an existing shared-cash reservation."""
        event_id = _event_id(event_id)
        for field, value in (("pair_id", pair_id), ("reservation_id", reservation_id), ("symbol", symbol)):
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
                raise ValueError(f"{field} is invalid")
        pair_id, reservation_id, symbol = pair_id.strip(), reservation_id.strip(), symbol.strip().upper()
        mismatch = _decimal(max_leg_mismatch, "max_leg_mismatch", nonnegative=True)
        if mismatch > Decimal("0.05"):
            raise ValueError("max_leg_mismatch cannot exceed 5%")
        payload = {
            "pair_id": pair_id, "reservation_id": reservation_id,
            "symbol": symbol, "max_leg_mismatch": str(mismatch),
        }
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            reservation = db.execute(
                "SELECT asset_class,status FROM portfolio_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if (
                reservation is None
                or reservation["status"] != "open"
                or reservation["asset_class"] != "crypto"
            ):
                raise ValueError("arbitrage pair requires an open crypto reservation")
            existing = db.execute(
                "SELECT reservation_id,symbol,max_leg_mismatch FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if existing is not None:
                raise ValueError("pair_id already exists")
            if not self._claim_event(db, event_id, "arbitrage_pair_created", payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            now = self._now()
            db.execute(
                "INSERT INTO portfolio_arbitrage_pairs(pair_id,reservation_id,symbol,max_leg_mismatch,status,created_at_ms,updated_at_ms) VALUES(?,?,?,?,?,?,?)",
                (pair_id, reservation_id, symbol, str(mismatch), "opening", now, now),
            )
        return {"status": "opening", "pair_id": pair_id, "paper_only": True}

    def set_arbitrage_pair_metadata(
        self, event_id: str, *, pair_id: str, strategy_direction: str,
    ) -> dict:
        """Persist immutable leg sides/direction before any simulated fill."""
        event_id = _event_id(event_id)
        if not isinstance(pair_id, str) or not pair_id.strip() or len(pair_id.strip()) > 128:
            raise ValueError("pair_id is invalid")
        pair_id = pair_id.strip()
        sides = {
            "spot_long_perpetual_short": ("BUY", "SELL"),
            "spot_short_perpetual_long": ("SELL", "BUY"),
        }
        if strategy_direction not in sides:
            raise ValueError("strategy_direction is invalid")
        spot_side, perpetual_side = sides[strategy_direction]
        payload = {
            "pair_id": pair_id,
            "strategy_direction": strategy_direction,
            "spot_side": spot_side,
            "perpetual_side": perpetual_side,
        }
        with self._transaction() as db:
            replay = self._existing_event_matches(db, event_id, payload)
            existing = db.execute(
                "SELECT event_id,strategy_direction,spot_side,perpetual_side "
                "FROM portfolio_arbitrage_pair_metadata WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if replay:
                if existing is not None and existing["event_id"] == event_id:
                    return {"status": "duplicate", **dict(existing), "pair_id": pair_id, "paper_only": True}
                raise ValueError("pair metadata replay requires reconciliation")
            if existing is not None:
                raise ValueError("arbitrage pair metadata is immutable once recorded")
            pair = db.execute(
                "SELECT status FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if pair is None or pair["status"] != "opening":
                raise ValueError("pair metadata requires an existing opening pair")
            if db.execute(
                "SELECT 1 FROM portfolio_fills WHERE reservation_id=("
                "SELECT reservation_id FROM portfolio_arbitrage_pairs WHERE pair_id=?) LIMIT 1",
                (pair_id,),
            ).fetchone():
                raise ValueError("pair metadata must be recorded before the first fill")
            self._claim_event(db, event_id, "arbitrage_pair_metadata", payload)
            db.execute(
                "INSERT INTO portfolio_arbitrage_pair_metadata("
                "pair_id,event_id,strategy_direction,spot_side,perpetual_side,created_at_ms"
                ") VALUES(?,?,?,?,?,?)",
                (pair_id, event_id, strategy_direction, spot_side, perpetual_side, self._now()),
            )
        return {"status": "recorded", **payload, "event_id": event_id, "paper_only": True}

    def record_arbitrage_leg_fill(
        self,
        event_id: str,
        *,
        pair_id: str,
        leg: str,
        fill_id: str,
        notional: str | int | Decimal,
        cash_consumption: str | int | Decimal,
        quantity: str | int | Decimal | None = None,
        average_price: str | int | Decimal | None = None,
    ) -> dict:
        """Atomically audit one leg fill, consume shared reserve, and update pair balance."""
        event_id = _event_id(event_id)
        for field, value in (("pair_id", pair_id), ("fill_id", fill_id)):
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
                raise ValueError(f"{field} is invalid")
        pair_id, fill_id = pair_id.strip(), fill_id.strip()
        if leg not in {"spot", "perpetual"}:
            raise ValueError("leg must be spot or perpetual")
        filled_notional = _decimal(notional, "notional", positive=True)
        consumed = _decimal(cash_consumption, "cash_consumption", positive=True)
        if (quantity is None) != (average_price is None):
            raise ValueError("quantity and average_price must be provided together")
        fill_quantity = _decimal(quantity, "quantity", positive=True) if quantity is not None else None
        fill_price = _decimal(average_price, "average_price", positive=True) if average_price is not None else None
        if fill_quantity is not None:
            calculated_notional = fill_quantity * fill_price
            if abs(calculated_notional - filled_notional) > max(
                Decimal("0.00000001"), filled_notional * Decimal("0.00000001")
            ):
                raise ValueError("fill quantity and average price do not match notional")
        payload = {
            "pair_id": pair_id, "leg": leg, "fill_id": fill_id,
            "notional": str(filled_notional), "cash_consumption": str(consumed),
        }
        if fill_quantity is not None:
            payload["quantity"] = str(fill_quantity)
            payload["average_price"] = str(fill_price)
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            pair = db.execute(
                "SELECT reservation_id,max_leg_mismatch,spot_filled,perpetual_filled,status "
                "FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if pair is None or pair["status"] not in {"opening", "balanced"}:
                raise ValueError("arbitrage pair is missing or not accepting fills")
            fill_hash, _ = self._payload_hash(payload)
            prior_fill = db.execute(
                "SELECT payload_hash FROM portfolio_fills WHERE fill_id=?", (fill_id,)
            ).fetchone()
            if prior_fill is not None:
                if prior_fill["payload_hash"] != fill_hash:
                    raise ValueError("fill_id was already used with a different payload")
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            reservation = db.execute(
                "SELECT asset_class,currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (pair["reservation_id"],),
            ).fetchone()
            if (
                reservation is None
                or reservation["asset_class"] != "crypto"
                or reservation["status"] != "open"
                or consumed > Decimal(reservation["remaining"])
            ):
                raise ValueError("arbitrage pair requires sufficient open crypto reservation")
            if not self._claim_event(db, event_id, "arbitrage_leg_fill", payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            db.execute(
                "INSERT INTO portfolio_fills(fill_id,event_id,payload_hash,reservation_id,created_at_ms) VALUES(?,?,?,?,?)",
                (fill_id, event_id, fill_hash, pair["reservation_id"], self._now()),
            )
            if fill_quantity is not None:
                db.execute(
                    "INSERT INTO portfolio_arbitrage_leg_fill_details(fill_id,pair_id,leg,quantity,average_price,notional,event_id,created_at_ms) VALUES(?,?,?,?,?,?,?,?)",
                    (fill_id, pair_id, leg, str(fill_quantity), str(fill_price), str(filled_notional), event_id, self._now()),
                )
            balance, reserved = self._cash_row(db, reservation["currency"])
            if consumed > balance or consumed > reserved:
                raise ValueError("reserved cash invariant violated")
            self._write_cash(db, reservation["currency"], balance-consumed, reserved-consumed)
            remaining = Decimal(reservation["remaining"]) - consumed
            db.execute(
                "UPDATE portfolio_reservations SET remaining=?,status=? WHERE reservation_id=?",
                (str(remaining), "consumed" if remaining == 0 else "open", pair["reservation_id"]),
            )
            spot = Decimal(pair["spot_filled"]) + (filled_notional if leg == "spot" else Decimal("0"))
            perp = Decimal(pair["perpetual_filled"]) + (filled_notional if leg == "perpetual" else Decimal("0"))
            mismatch = abs(spot-perp) / max(spot,perp) if spot and perp else Decimal("1")
            status = "opening" if not spot or not perp else (
                "balanced" if mismatch <= Decimal(pair["max_leg_mismatch"]) else "imbalanced"
            )
            db.execute(
                "UPDATE portfolio_arbitrage_pairs SET spot_filled=?,perpetual_filled=?,status=?,updated_at_ms=? WHERE pair_id=?",
                (str(spot),str(perp),status,self._now(),pair_id),
            )
        return {
            "status": status, "pair_id": pair_id,
            "spot_filled": str(spot), "perpetual_filled": str(perp),
            "leg_mismatch": str(mismatch), "paper_only": True,
        }

    def close_arbitrage_pair(
        self,
        event_id: str,
        *,
        pair_id: str,
        spot_closed_quantity: str | int | Decimal,
        perpetual_closed_quantity: str | int | Decimal,
        cash_flows: list[dict],
    ) -> dict:
        """Atomically close every recorded fill by quantity and book all cash flows.

        Entry fills must include immutable quantity and average-price details.
        Partial exits are rejected; an emergency exit of a single filled leg is
        supported when the peer leg has zero recorded quantity.
        """
        event_id = _event_id(event_id)
        if not isinstance(pair_id, str) or not pair_id.strip() or len(pair_id) > 128:
            raise ValueError("pair_id is invalid")
        pair_id = pair_id.strip()
        spot_closed = _decimal(spot_closed_quantity, "spot_closed_quantity", nonnegative=True)
        perp_closed = _decimal(perpetual_closed_quantity, "perpetual_closed_quantity", nonnegative=True)
        if spot_closed == 0 and perp_closed == 0:
            raise ValueError("at least one executed leg must be unwound")
        if not isinstance(cash_flows, list) or len(cash_flows) > 20:
            raise ValueError("cash_flows must be a list with at most 20 items")
        normalized_flows = []
        allowed_types = {"funding_income", "trading_fee", "realized_pnl", "borrow_cost"}
        seen_ids = {event_id}
        for index, flow in enumerate(cash_flows):
            if not isinstance(flow, dict):
                raise ValueError(f"cash_flows[{index}] must be an object")
            flow_event_id = _event_id(flow.get("event_id"))
            if flow_event_id in seen_ids:
                raise ValueError("cash flow event IDs must be unique")
            seen_ids.add(flow_event_id)
            amount = _decimal(flow.get("amount"), f"cash_flows[{index}].amount")
            if amount == 0:
                raise ValueError("cash flow amount cannot be zero")
            flow_type = flow.get("flow_type")
            if not isinstance(flow_type, str) or flow_type not in allowed_types:
                raise ValueError("unsupported arbitrage close cash flow type")
            reference_id = flow.get("reference_id")
            if not isinstance(reference_id, str) or not reference_id.strip() or len(reference_id) > 128:
                raise ValueError("cash flow reference_id is invalid")
            normalized_flows.append({
                "event_id": flow_event_id,
                "amount": str(amount),
                "flow_type": flow_type,
                "reference_id": reference_id.strip(),
            })
        payload = {
            "pair_id": pair_id,
            "spot_closed_quantity": str(spot_closed),
            "perpetual_closed_quantity": str(perp_closed),
            "cash_flows": normalized_flows,
        }
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, payload):
                existing = db.execute(
                    "SELECT pair_id FROM portfolio_arbitrage_closures_v2 WHERE pair_id=? AND event_id=?",
                    (pair_id, event_id),
                ).fetchone()
                if existing is not None:
                    return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
                raise ValueError("close event exists without durable closure record")
            pair = db.execute(
                "SELECT reservation_id,spot_filled,perpetual_filled,status "
                "FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if pair is None or pair["status"] not in {"opening", "balanced", "imbalanced"}:
                raise ValueError("arbitrage pair is missing or already terminal")
            fill_rows = db.execute(
                "SELECT d.fill_id,d.leg,d.quantity,d.average_price,d.notional,d.event_id,"
                "f.event_id AS ledger_event_id,e.event_type,e.payload_json "
                "FROM portfolio_arbitrage_leg_fill_details d "
                "LEFT JOIN portfolio_fills f ON f.fill_id=d.fill_id "
                "LEFT JOIN portfolio_events e ON e.event_id=d.event_id "
                "WHERE d.pair_id=? ORDER BY d.created_at_ms,d.fill_id",
                (pair_id,),
            ).fetchall()
            total_fill_count = db.execute(
                "SELECT COUNT(*) FROM portfolio_fills WHERE reservation_id=?",
                (pair["reservation_id"],),
            ).fetchone()[0]
            if len(fill_rows) != total_fill_count:
                raise ValueError("every entry fill must have immutable quantity and price details before close")
            quantities = {"spot": Decimal("0"), "perpetual": Decimal("0")}
            notionals = {"spot": Decimal("0"), "perpetual": Decimal("0")}
            for fill in fill_rows:
                try:
                    quantity = Decimal(fill["quantity"])
                    price = Decimal(fill["average_price"])
                    notional = Decimal(fill["notional"])
                    fill_payload = json.loads(fill["payload_json"])
                    if (
                        not isinstance(fill_payload, dict)
                        or fill["leg"] not in quantities
                        or fill["event_type"] != "arbitrage_leg_fill"
                        or fill["ledger_event_id"] != fill["event_id"]
                        or not quantity.is_finite() or quantity <= 0
                        or not price.is_finite() or price <= 0
                        or not notional.is_finite() or notional <= 0
                        or abs(quantity * price - notional) > max(
                            Decimal("0.00000001"), notional * Decimal("0.00000001")
                        )
                        or fill_payload.get("pair_id") != pair_id
                        or fill_payload.get("leg") != fill["leg"]
                        or Decimal(fill_payload.get("quantity")) != quantity
                        or Decimal(fill_payload.get("average_price")) != price
                        or Decimal(fill_payload.get("notional")) != notional
                    ):
                        raise ValueError("entry fill detail mismatch")
                    quantities[fill["leg"]] += quantity
                    notionals[fill["leg"]] += notional
                except (TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
                    raise ValueError("entry fill quantity/price evidence is invalid") from None
            if (
                notionals["spot"] != Decimal(pair["spot_filled"])
                or notionals["perpetual"] != Decimal(pair["perpetual_filled"])
            ):
                raise ValueError("entry fill details do not reconcile to paired-leg notionals")
            quantity_tolerance = Decimal("0.00000001")
            for leg, closed_quantity in (
                ("spot", spot_closed), ("perpetual", perp_closed),
            ):
                entry_quantity = quantities[leg]
                if entry_quantity == 0 and closed_quantity != 0:
                    raise ValueError(f"cannot close {leg} without recorded exposure")
                if entry_quantity > 0 and (
                    closed_quantity <= 0
                    or abs(closed_quantity - entry_quantity) / entry_quantity > quantity_tolerance
                ):
                    raise ValueError(f"{leg} close quantity does not fully cover recorded exposure")
            reservation = db.execute(
                "SELECT currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (pair["reservation_id"],),
            ).fetchone()
            if reservation is None:
                raise ValueError("arbitrage pair reservation is missing")
            remaining = Decimal(reservation["remaining"])
            balance, reserved = self._cash_row(db, reservation["currency"])
            if remaining > 0:
                if reservation["status"] != "open" or remaining > reserved:
                    raise ValueError("arbitrage reservation invariant violated")
                reserved -= remaining
                db.execute(
                    "UPDATE portfolio_reservations SET remaining='0',status='released' WHERE reservation_id=?",
                    (pair["reservation_id"],),
                )
            running_balance = balance
            for flow in normalized_flows:
                flow_payload = {
                    "asset_class": "crypto",
                    "currency": reservation["currency"],
                    "amount": flow["amount"],
                    "flow_type": flow["flow_type"],
                    "reference_id": flow["reference_id"],
                    "pair_id": pair_id,
                }
                if self._existing_event_matches(db, flow["event_id"], flow_payload):
                    raise ValueError("close cash flow event was already used outside this close")
                running_balance += Decimal(flow["amount"])
                if running_balance < reserved:
                    raise ValueError("close cash flows would violate shared cash/reservation invariant")
                audit_payload = {
                    **flow_payload,
                    "balance_before": str(running_balance - Decimal(flow["amount"])),
                    "balance_after": str(running_balance),
                }
                self._claim_event(
                    db, flow["event_id"], "cash_flow", flow_payload,
                    audit_payload=audit_payload,
                )
            if not self._claim_event(db, event_id, "arbitrage_pair_closed", payload):
                raise ValueError("close event could not be claimed")
            db.execute(
                "INSERT INTO portfolio_arbitrage_closures_v2(pair_id,event_id,spot_closed_quantity,perpetual_closed_quantity,cash_flows_json,created_at_ms) VALUES(?,?,?,?,?,?)",
                (pair_id, event_id, str(spot_closed), str(perp_closed), json.dumps(normalized_flows, sort_keys=True, separators=(",", ":")), self._now()),
            )
            self._write_cash(db, reservation["currency"], running_balance, reserved)
            db.execute(
                "UPDATE portfolio_arbitrage_pairs SET status='closed',updated_at_ms=? WHERE pair_id=?",
                (self._now(), pair_id),
            )
        return {
            "status": "closed",
            "pair_id": pair_id,
            "released_reserve": str(remaining),
            "cash_flow_count": len(normalized_flows),
            "paper_only": True,
        }

    def cancel_arbitrage_pair(self, event_id: str, *, pair_id: str, reason: str) -> dict:
        """Cancel an incomplete pair and atomically release only unused reserved cash.

        Consumed fills are not refunded; their emergency unwind must be modeled
        separately and its costs recorded as distinct cash-flow events.
        """
        event_id = _event_id(event_id)
        if not isinstance(pair_id, str) or not pair_id.strip() or len(pair_id) > 128:
            raise ValueError("pair_id is invalid")
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 256:
            raise ValueError("reason is invalid")
        pair_id, reason = pair_id.strip(), reason.strip()
        payload = {"pair_id": pair_id, "reason": reason}
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            pair = db.execute(
                "SELECT reservation_id,status FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if pair is None:
                raise ValueError("arbitrage pair does not exist")
            if pair["status"] != "opening":
                raise ValueError("only an unbalanced-free opening pair can be cancelled; filled legs require an explicit emergency unwind")
            filled = db.execute(
                "SELECT spot_filled,perpetual_filled FROM portfolio_arbitrage_pairs WHERE pair_id=?",
                (pair_id,),
            ).fetchone()
            if Decimal(filled["spot_filled"]) != 0 or Decimal(filled["perpetual_filled"]) != 0:
                raise ValueError("pair has executed exposure; record emergency unwind fills before cancellation")
            reservation = db.execute(
                "SELECT currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (pair["reservation_id"],),
            ).fetchone()
            if reservation is None:
                raise ValueError("arbitrage pair reservation does not exist")
            if not self._claim_event(db, event_id, "arbitrage_pair_cancelled", payload):
                return {"status": "duplicate", "pair_id": pair_id, "paper_only": True}
            remaining = Decimal(reservation["remaining"])
            if remaining > 0:
                if reservation["status"] != "open":
                    raise ValueError("arbitrage pair reservation is not open")
                balance, reserved = self._cash_row(db, reservation["currency"])
                if remaining > reserved:
                    raise ValueError("reserved cash invariant violated")
                self._write_cash(db, reservation["currency"], balance, reserved - remaining)
                db.execute(
                    "UPDATE portfolio_reservations SET remaining='0',status='released' WHERE reservation_id=?",
                    (pair["reservation_id"],),
                )
            db.execute(
                "UPDATE portfolio_arbitrage_pairs SET status='cancelled',updated_at_ms=? WHERE pair_id=?",
                (self._now(), pair_id),
            )
        return {
            "status": "cancelled", "pair_id": pair_id,
            "released_amount": str(remaining), "reason": reason, "paper_only": True,
        }

    def apply_cash_flow(
        self,
        event_id: str,
        *,
        asset_class: str,
        currency: str,
        amount: str | int | Decimal,
        flow_type: str,
        reference_id: str,
        order_id: str | None = None,
        position_id: str | None = None,
        pair_id: str | None = None,
    ) -> dict:
        """Apply an audited funding, fee, or realized-PnL cash flow exactly once.

        Positive amounts credit cash; negative amounts debit only unreserved cash.
        This deliberately does not create a position or margin model.
        """
        event_id = _event_id(event_id)
        if asset_class not in _ASSET_CLASSES:
            raise ValueError("asset_class must be crypto or us_equity_perp")
        currency = _currency(currency, "currency")
        value = _decimal(amount, "amount")
        if value == 0:
            raise ValueError("cash flow amount cannot be zero")
        if flow_type not in {"funding_income", "trading_fee", "realized_pnl", "borrow_cost"}:
            raise ValueError("unsupported cash flow type")
        if not isinstance(reference_id, str) or not reference_id.strip() or len(reference_id) > 128:
            raise ValueError("reference_id is invalid")
        reference_id = reference_id.strip()
        order_id = _optional_reference(order_id, "order_id")
        position_id = _optional_reference(position_id, "position_id")
        pair_id = _optional_reference(pair_id, "pair_id")
        request_payload = {
            "asset_class": asset_class,
            "currency": currency,
            "amount": str(value),
            "flow_type": flow_type,
            "reference_id": reference_id,
        }
        # Omit absent fields to preserve idempotent replay compatibility with
        # events written before explicit order/position correlation was added.
        if order_id is not None:
            request_payload["order_id"] = order_id
        if position_id is not None:
            request_payload["position_id"] = position_id
        if pair_id is not None:
            request_payload["pair_id"] = pair_id
        with self._transaction() as db:
            if pair_id is not None and db.execute(
                "SELECT 1 FROM portfolio_arbitrage_pairs WHERE pair_id=?", (pair_id,)
            ).fetchone() is None:
                raise ValueError("cash flow references an unknown arbitrage pair")
            if self._existing_event_matches(db, event_id, request_payload):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            balance, reserved = self._cash_row(db, currency)
            available = balance - reserved
            if value < 0 and -value > available:
                raise ValueError("cash flow debit exceeds unreserved cash")
            new_balance = balance + value
            if new_balance < reserved:
                raise ValueError("cash flow would violate reserved cash invariant")
            payload = {
                **request_payload,
                "balance_before": str(balance),
                "balance_after": str(new_balance),
            }
            if not self._claim_event(
                db, event_id, "cash_flow", request_payload, audit_payload=payload,
            ):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            self._write_cash(db, currency, new_balance, reserved)
        return {"status": "applied", "event_id": event_id, **payload, "paper_only": True}


    def apply_reserved_cash_flow(
        self,
        event_id: str,
        *,
        reservation_id: str,
        amount: str | int | Decimal,
        flow_type: str,
        reference_id: str,
        order_id: str | None = None,
        position_id: str | None = None,
    ) -> dict:
        """Debit a fee/cost from its own reservation without touching free cash."""
        event_id = _event_id(event_id)
        if not isinstance(reservation_id, str) or not reservation_id.strip() or len(reservation_id) > 128:
            raise ValueError("reservation_id is invalid")
        reservation_id = reservation_id.strip()
        value = _decimal(amount, "amount")
        if value >= 0:
            raise ValueError("reserved cash flow must be a negative debit")
        if flow_type not in {"trading_fee", "borrow_cost"}:
            raise ValueError("reserved cash flow supports only trading_fee or borrow_cost")
        if not isinstance(reference_id, str) or not reference_id.strip() or len(reference_id) > 128:
            raise ValueError("reference_id is invalid")
        reference_id = reference_id.strip()
        order_id = _optional_reference(order_id, "order_id")
        position_id = _optional_reference(position_id, "position_id")
        request_payload = {
            "reservation_id": reservation_id,
            "amount": str(value),
            "flow_type": flow_type,
            "reference_id": reference_id,
        }
        if order_id is not None:
            request_payload["order_id"] = order_id
        if position_id is not None:
            request_payload["position_id"] = position_id
        with self._transaction() as db:
            if self._existing_event_matches(db, event_id, request_payload):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            reservation = db.execute(
                "SELECT asset_class,currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation["status"] != "open":
                raise ValueError("reserved cash flow requires an open reservation")
            debit = -value
            remaining = Decimal(reservation["remaining"])
            balance, reserved = self._cash_row(db, reservation["currency"])
            if debit > remaining or debit > reserved or debit > balance:
                raise ValueError("reserved cash flow exceeds reservation")
            new_remaining = remaining - debit
            payload = {
                **request_payload,
                "asset_class": reservation["asset_class"],
                "currency": reservation["currency"],
                "balance_before": str(balance),
                "balance_after": str(balance - debit),
            }
            if not self._claim_event(
                db, event_id, "cash_flow_reserved", request_payload,
                audit_payload=payload,
            ):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            self._write_cash(
                db, reservation["currency"], balance - debit, reserved - debit,
            )
            db.execute(
                "UPDATE portfolio_reservations SET remaining=?,status=? WHERE reservation_id=?",
                (str(new_remaining), "consumed" if new_remaining == 0 else "open", reservation_id),
            )
        return {"status": "applied", "event_id": event_id, **payload, "paper_only": True}

    def release_cash(
        self,
        event_id: str,
        *,
        reservation_id: str,
        amount: str | int | Decimal | None = None,
    ) -> dict:
        event_id = _event_id(event_id)
        if not isinstance(reservation_id, str) or not reservation_id.strip():
            raise ValueError("reservation_id is invalid")
        reservation_id = reservation_id.strip()
        with self._transaction() as db:
            row = db.execute(
                "SELECT asset_class,currency,remaining,status FROM portfolio_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if row is None:
                raise ValueError("reservation does not exist")
            request_payload = {
                "reservation_id": reservation_id,
                "requested_amount": None if amount is None else str(_decimal(amount, "amount", positive=True)),
            }
            if self._existing_event_matches(db, event_id, request_payload):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            remaining = Decimal(row["remaining"])
            release = remaining if amount is None else _decimal(amount, "amount", positive=True)
            if row["status"] != "open" or release > remaining:
                raise ValueError("reservation is not open or release exceeds remaining amount")
            payload = {
                "reservation_id": reservation_id, "amount": str(release),
                "currency": row["currency"], "asset_class": row["asset_class"],
            }
            if not self._claim_event(
                db, event_id, "cash_release", request_payload, audit_payload=payload,
            ):
                return {"status": "duplicate", "event_id": event_id, "paper_only": True}
            balance, reserved = self._cash_row(db, row["currency"])
            if release > reserved:
                raise ValueError("reserved cash invariant violated")
            new_remaining = remaining - release
            self._write_cash(db, row["currency"], balance, reserved - release)
            db.execute(
                "UPDATE portfolio_reservations SET remaining=?,status=? WHERE reservation_id=?",
                (str(new_remaining), "released" if new_remaining == 0 else "open", reservation_id),
            )
        return {"status": "released", "event_id": event_id, **payload, "paper_only": True}


    def audit_integrity(self) -> dict:
        """Read-only consistency audit for cash, reservations and arbitrage pairs.

        The audit never repairs or mutates account state. Any finding is returned
        as a blocker so callers can pause new paper entries pending reconciliation.
        """
        from collections import defaultdict

        issues = []
        with self._connect() as db:
            cash_rows = db.execute(
                "SELECT currency,balance,reserved FROM portfolio_cash ORDER BY currency"
            ).fetchall()
            reservation_rows = db.execute(
                "SELECT reservation_id,asset_class,currency,amount,remaining,status "
                "FROM portfolio_reservations ORDER BY reservation_id"
            ).fetchall()
            pair_rows = db.execute(
                "SELECT pair_id,reservation_id,max_leg_mismatch,spot_filled,perpetual_filled,status "
                "FROM portfolio_arbitrage_pairs ORDER BY pair_id"
            ).fetchall()
            known_pair_ids = {row["pair_id"] for row in pair_rows}
            closure_rows = db.execute(
                "SELECT c.pair_id,c.event_id,c.spot_closed_quantity,c.perpetual_closed_quantity,"
                "c.cash_flows_json,e.event_type,e.payload_json FROM portfolio_arbitrage_closures_v2 c "
                "LEFT JOIN portfolio_events e ON e.event_id=c.event_id ORDER BY c.pair_id"
            ).fetchall()
            closures_by_pair = {row["pair_id"]: dict(row) for row in closure_rows}
            leg_detail_rows = db.execute(
                "SELECT fill_id,pair_id,leg,quantity,average_price,notional,event_id "
                "FROM portfolio_arbitrage_leg_fill_details ORDER BY pair_id,created_at_ms,fill_id"
            ).fetchall()
            leg_details_by_pair = defaultdict(list)
            for detail in leg_detail_rows:
                leg_details_by_pair[detail["pair_id"]].append(dict(detail))
            fill_rows = db.execute(
                "SELECT f.fill_id,f.event_id,f.reservation_id,e.event_type,e.payload_json "
                "FROM portfolio_fills f LEFT JOIN portfolio_events e ON e.event_id=f.event_id "
                "ORDER BY f.created_at_ms,f.fill_id"
            ).fetchall()
            cash_flow_rows = db.execute(
                "SELECT event_id,payload_json FROM portfolio_events "
                "WHERE event_type='cash_flow' ORDER BY created_at_ms,event_id"
            ).fetchall()

            # Cash-flow events are immutable but may have been imported from
            # older schemas or written by external adapters. Validate their
            # canonical business fields before treating the ledger as healthy.
            allowed_flow_types = {
                "funding_income", "trading_fee", "realized_pnl", "borrow_cost",
            }
            for row in cash_flow_rows:
                event_id = row["event_id"]
                try:
                    payload = json.loads(row["payload_json"])
                    if not isinstance(payload, dict):
                        raise ValueError("cash flow payload must be an object")
                    if payload.get("asset_class") not in _ASSET_CLASSES:
                        raise ValueError("invalid asset class")
                    currency = payload.get("currency")
                    if not isinstance(currency, str) or not currency or currency != currency.upper():
                        raise ValueError("invalid currency")
                    amount = Decimal(payload.get("amount"))
                    if not amount.is_finite() or amount == 0:
                        raise ValueError("invalid amount")
                    if payload.get("flow_type") not in allowed_flow_types:
                        raise ValueError("invalid flow type")
                    reference_id = payload.get("reference_id")
                    if not isinstance(reference_id, str) or not reference_id.strip() or len(reference_id) > 128:
                        raise ValueError("invalid reference")
                    for field_name in ("order_id", "position_id", "reservation_id", "pair_id"):
                        if field_name in payload:
                            reference = payload[field_name]
                            if not isinstance(reference, str) or not reference.strip() or len(reference) > 128:
                                raise ValueError(f"invalid {field_name}")
                    if "pair_id" in payload and payload["pair_id"] not in known_pair_ids:
                        raise ValueError("unknown arbitrage pair reference")
                    if row["event_id"] and payload.get("reservation_id") is not None:
                        if payload.get("flow_type") not in {"trading_fee", "borrow_cost"}:
                            raise ValueError("reserved cash flow type is invalid")
                except (ValueError, TypeError, KeyError, InvalidOperation, json.JSONDecodeError):
                    issues.append({
                        "code": "cash_flow_event_payload_invalid",
                        "reference": event_id,
                    })

            reserved_by_currency = defaultdict(Decimal)
            reservations_by_id = {}
            for row in reservation_rows:
                item = dict(row)
                reservations_by_id[item["reservation_id"]] = item
                try:
                    amount = Decimal(item["amount"])
                    remaining = Decimal(item["remaining"])
                    if not amount.is_finite() or not remaining.is_finite():
                        raise InvalidOperation
                    if amount <= 0 or remaining < 0 or remaining > amount:
                        issues.append({
                            "code": "reservation_amount_invalid",
                            "reference": item["reservation_id"],
                        })
                    if item["status"] == "open":
                        if remaining <= 0:
                            issues.append({
                                "code": "open_reservation_without_remaining",
                                "reference": item["reservation_id"],
                            })
                        reserved_by_currency[item["currency"]] += remaining
                    elif item["status"] in {"released", "consumed"} and remaining != 0:
                        issues.append({
                            "code": "closed_reservation_has_remaining",
                            "reference": item["reservation_id"],
                        })
                    elif item["status"] not in {"open", "released", "consumed"}:
                        issues.append({
                            "code": "reservation_status_invalid",
                            "reference": item["reservation_id"],
                        })
                except (InvalidOperation, ValueError):
                    issues.append({
                        "code": "reservation_decimal_invalid",
                        "reference": item["reservation_id"],
                    })

            cash_currencies = set()
            for row in cash_rows:
                currency = row["currency"]
                cash_currencies.add(currency)
                try:
                    balance = Decimal(row["balance"])
                    reserved = Decimal(row["reserved"])
                    if not balance.is_finite() or not reserved.is_finite():
                        raise InvalidOperation
                    if balance < 0 or reserved < 0 or reserved > balance:
                        issues.append({
                            "code": "cash_balance_invariant_broken",
                            "reference": currency,
                        })
                    if reserved != reserved_by_currency[currency]:
                        issues.append({
                            "code": "cash_reservation_total_mismatch",
                            "reference": currency,
                            "ledger_reserved": str(reserved),
                            "reservation_rows_total": str(reserved_by_currency[currency]),
                        })
                except (InvalidOperation, ValueError):
                    issues.append({
                        "code": "cash_decimal_invalid",
                        "reference": currency,
                    })

            for currency, reserved in reserved_by_currency.items():
                if currency not in cash_currencies and reserved != 0:
                    issues.append({
                        "code": "reservation_currency_missing_cash_row",
                        "reference": currency,
                    })

            pairs_by_reservation = defaultdict(list)
            for pair_row in pair_rows:
                reservation = reservations_by_id.get(pair_row["reservation_id"])
                if reservation is None:
                    issues.append({
                        "code": "arbitrage_pair_reservation_missing",
                        "reference": pair_row["pair_id"],
                    })
                elif reservation["asset_class"] != "crypto":
                    issues.append({
                        "code": "arbitrage_pair_asset_class_invalid",
                        "reference": pair_row["pair_id"],
                    })
                pairs_by_reservation[pair_row["reservation_id"]].append(dict(pair_row))
            pair_by_reservation = {}
            for reservation_id, pairs in pairs_by_reservation.items():
                if len(pairs) > 1:
                    issues.append({
                        "code": "arbitrage_reservation_reused",
                        "reference": reservation_id,
                        "pair_ids": sorted(item["pair_id"] for item in pairs),
                    })
                else:
                    pair_by_reservation[reservation_id] = pairs[0]
            observed_fills = defaultdict(lambda: {"spot": Decimal("0"), "perpetual": Decimal("0")})
            for row in fill_rows:
                fill = dict(row)
                reservation = reservations_by_id.get(fill["reservation_id"])
                if reservation is None:
                    issues.append({
                        "code": "fill_reservation_missing",
                        "reference": fill["fill_id"],
                    })
                    continue
                if fill["event_type"] != "arbitrage_leg_fill" or fill["payload_json"] is None:
                    issues.append({
                        "code": "fill_event_missing_or_invalid",
                        "reference": fill["fill_id"],
                    })
                    continue
                pair = pair_by_reservation.get(fill["reservation_id"])
                if pair is None:
                    issues.append({
                        "code": "fill_pair_missing",
                        "reference": fill["fill_id"],
                    })
                    continue
                try:
                    payload = json.loads(fill["payload_json"])
                    if payload.get("fill_id") != fill["fill_id"]:
                        raise ValueError("fill id mismatch")
                    if payload.get("pair_id") != pair["pair_id"]:
                        raise ValueError("fill pair id mismatch")
                    leg = payload.get("leg")
                    if leg not in {"spot", "perpetual"}:
                        raise ValueError("invalid fill leg")
                    notional = Decimal(payload["notional"])
                    if not notional.is_finite() or notional <= 0:
                        raise ValueError("invalid fill notional")
                    observed_fills[fill["reservation_id"]][leg] += notional
                except (ValueError, TypeError, KeyError, InvalidOperation, json.JSONDecodeError):
                    issues.append({
                        "code": "fill_event_payload_invalid",
                        "reference": fill["fill_id"],
                    })

            for row in pair_rows:
                item = dict(row)
                observed = observed_fills[item["reservation_id"]]
                reservation = reservations_by_id.get(item["reservation_id"])
                if reservation is None:
                    issues.append({
                        "code": "arbitrage_pair_reservation_missing",
                        "reference": item["pair_id"],
                    })
                    continue
                try:
                    spot = Decimal(item["spot_filled"])
                    perpetual = Decimal(item["perpetual_filled"])
                    if not spot.is_finite() or not perpetual.is_finite() or spot < 0 or perpetual < 0:
                        raise InvalidOperation
                    if spot != observed["spot"] or perpetual != observed["perpetual"]:
                        issues.append({
                            "code": "arbitrage_pair_fill_totals_mismatch",
                            "reference": item["pair_id"],
                            "stored_spot": str(spot),
                            "observed_spot": str(observed["spot"]),
                            "stored_perpetual": str(perpetual),
                            "observed_perpetual": str(observed["perpetual"]),
                        })
                    if item["status"] == "balanced" and spot == 0 and perpetual == 0:
                        issues.append({
                            "code": "balanced_pair_without_fills",
                            "reference": item["pair_id"],
                        })
                    if item["status"] == "cancelled" and (spot > 0 or perpetual > 0):
                        issues.append({
                            "code": "cancelled_pair_has_exposure",
                            "reference": item["pair_id"],
                        })
                    closure = closures_by_pair.get(item["pair_id"])
                    if closure is not None and closure.get("event_type") != "arbitrage_pair_closed":
                        issues.append({
                            "code": "arbitrage_close_event_missing_or_invalid",
                            "reference": item["pair_id"],
                        })
                    if item["status"] == "closed":
                        if closure is None:
                            issues.append({
                                "code": "closed_pair_missing_closure_record",
                                "reference": item["pair_id"],
                            })
                        else:
                            try:
                                closed_spot = Decimal(closure["spot_closed_quantity"])
                                closed_perp = Decimal(closure["perpetual_closed_quantity"])
                                close_payload = json.loads(closure["payload_json"])
                                stored_flows = json.loads(closure.get("cash_flows_json", "[]"))
                                details = leg_details_by_pair.get(item["pair_id"], [])
                                detail_quantities = {"spot": Decimal("0"), "perpetual": Decimal("0")}
                                for detail in details:
                                    quantity = Decimal(detail["quantity"])
                                    price = Decimal(detail["average_price"])
                                    notional = Decimal(detail["notional"])
                                    if (
                                        detail["leg"] not in detail_quantities
                                        or not quantity.is_finite() or quantity <= 0
                                        or not price.is_finite() or price <= 0
                                        or not notional.is_finite() or notional <= 0
                                        or abs(quantity * price - notional) > max(
                                            Decimal("0.00000001"), notional * Decimal("0.00000001")
                                        )
                                    ):
                                        raise InvalidOperation
                                    detail_quantities[detail["leg"]] += quantity
                                expected_fill_count = sum(
                                    1 for fill in fill_rows
                                    if fill["reservation_id"] == item["reservation_id"]
                                )
                                quantity_tolerance = Decimal("0.00000001")
                                if (
                                    not closed_spot.is_finite()
                                    or not closed_perp.is_finite()
                                    or closed_spot < 0
                                    or closed_perp < 0
                                    or (closed_spot == 0 and closed_perp == 0)
                                    or not isinstance(close_payload, dict)
                                    or close_payload.get("pair_id") != item["pair_id"]
                                    or Decimal(close_payload.get("spot_closed_quantity")) != closed_spot
                                    or Decimal(close_payload.get("perpetual_closed_quantity")) != closed_perp
                                    or close_payload.get("cash_flows") != stored_flows
                                    or len(details) != expected_fill_count
                                ):
                                    raise InvalidOperation
                                if (
                                    (detail_quantities["spot"] == 0 and closed_spot != 0)
                                    or (detail_quantities["perpetual"] == 0 and closed_perp != 0)
                                    or (detail_quantities["spot"] > 0 and (
                                        closed_spot <= 0 or abs(closed_spot - detail_quantities["spot"]) / detail_quantities["spot"] > quantity_tolerance
                                    ))
                                    or (detail_quantities["perpetual"] > 0 and (
                                        closed_perp <= 0 or abs(closed_perp - detail_quantities["perpetual"]) / detail_quantities["perpetual"] > quantity_tolerance
                                    ))
                                ):
                                    issues.append({
                                        "code": "arbitrage_close_fill_mismatch",
                                        "reference": item["pair_id"],
                                    })
                            except (InvalidOperation, ZeroDivisionError, ValueError, TypeError, json.JSONDecodeError):
                                issues.append({
                                    "code": "arbitrage_close_record_invalid",
                                    "reference": item["pair_id"],
                                })
                    elif closure is not None:
                        issues.append({
                            "code": "nonterminal_pair_has_close_record",
                            "reference": item["pair_id"],
                        })
                    if item["status"] not in {"opening", "balanced", "imbalanced", "closed", "cancelled"}:
                        issues.append({
                            "code": "arbitrage_pair_status_invalid",
                            "reference": item["pair_id"],
                        })
                except (InvalidOperation, ValueError):
                    issues.append({
                        "code": "arbitrage_pair_fill_decimal_invalid",
                        "reference": item["pair_id"],
                    })

        return {
            "status": "healthy" if not issues else "reconciliation_required",
            "account_id": self.account_id,
            "issue_count": len(issues),
            "issues": issues,
            "read_only": True,
            "paper_only": True,
            "new_entries_allowed": not issues,
        }
