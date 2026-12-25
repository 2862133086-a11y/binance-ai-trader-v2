"""Immutable versioned catalog snapshots and change audit for TradFi candidates.

Only complete, successful Binance exchangeInfo responses may be appended.
Absence is recorded as MISSING, never silently treated as an official delisting.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any


class TradFiCatalogStore:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tradfi_catalog_snapshots (
                    version INTEGER PRIMARY KEY,
                    snapshot_hash TEXT NOT NULL UNIQUE,
                    observed_at_ms INTEGER NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tradfi_catalog_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version INTEGER NOT NULL,
                    symbol TEXT NOT NULL,
                    change_type TEXT NOT NULL,
                    previous_json TEXT,
                    current_json TEXT,
                    created_at_ms INTEGER NOT NULL,
                    UNIQUE(version, symbol, change_type)
                );
                CREATE TRIGGER IF NOT EXISTS tradfi_catalog_snapshots_no_update
                BEFORE UPDATE ON tradfi_catalog_snapshots BEGIN
                    SELECT RAISE(ABORT, 'catalog snapshots are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS tradfi_catalog_snapshots_no_delete
                BEFORE DELETE ON tradfi_catalog_snapshots BEGIN
                    SELECT RAISE(ABORT, 'catalog snapshots are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS tradfi_catalog_audit_no_update
                BEFORE UPDATE ON tradfi_catalog_audit BEGIN
                    SELECT RAISE(ABORT, 'catalog audit is immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS tradfi_catalog_audit_no_delete
                BEFORE DELETE ON tradfi_catalog_audit BEGIN
                    SELECT RAISE(ABORT, 'catalog audit is immutable');
                END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @staticmethod
    def _symbol_map(snapshot: dict) -> dict[str, dict]:
        symbols = snapshot.get("symbols")
        if not isinstance(symbols, list):
            raise ValueError("snapshot symbols must be a list")
        result = {}
        for item in symbols:
            if not isinstance(item, dict):
                raise ValueError("catalog symbol record must be an object")
            symbol = item.get("symbol")
            if not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper():
                raise ValueError("catalog symbol is invalid")
            if symbol in result:
                raise ValueError("catalog contains duplicate symbols")
            result[symbol] = item
        return result

    def append_snapshot(
        self, snapshot: dict, *, observed_at_ms: int, complete: bool,
    ) -> dict:
        if not isinstance(snapshot, dict) or snapshot.get("source") != "binance_usdm_exchange_info":
            raise ValueError("snapshot source is not Binance USD-M exchangeInfo")
        if snapshot.get("contract_type") != "BINANCE_USDM_NON_COIN_CANDIDATES":
            raise ValueError("snapshot candidate universe is invalid")
        if not isinstance(complete, bool) or not complete:
            raise ValueError("only a complete authoritative catalog snapshot can be appended")
        if isinstance(observed_at_ms, bool) or not isinstance(observed_at_ms, int) or observed_at_ms <= 0:
            raise ValueError("observed_at_ms must be a positive integer")
        symbols = self._symbol_map(snapshot)
        payload = dict(snapshot)
        payload["observed_at_ms"] = observed_at_ms
        payload["count"] = len(symbols)
        encoded = self._canonical(payload)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT version FROM tradfi_catalog_snapshots WHERE snapshot_hash=?",
                    (digest,),
                ).fetchone()
                if existing is not None:
                    db.execute("COMMIT")
                    return {"status": "duplicate", "version": existing["version"],
                            "snapshot_hash": digest, "changes": [], "paper_only": True}
                prior_row = db.execute(
                    "SELECT version,payload_json FROM tradfi_catalog_snapshots "
                    "ORDER BY version DESC LIMIT 1"
                ).fetchone()
                prior = {}
                if prior_row is not None:
                    prior = self._symbol_map(json.loads(prior_row["payload_json"]))
                version = 1 if prior_row is None else int(prior_row["version"]) + 1
                changes = []
                for symbol in sorted(set(prior) | set(symbols)):
                    old, new = prior.get(symbol), symbols.get(symbol)
                    if old is None:
                        last_audit = db.execute(
                            "SELECT change_type FROM tradfi_catalog_audit "
                            "WHERE symbol=? ORDER BY version DESC,audit_id DESC LIMIT 1",
                            (symbol,),
                        ).fetchone()
                        kind = "RESTORED" if (
                            last_audit is not None and last_audit["change_type"] == "MISSING"
                        ) else "ADDED"
                    elif new is None:
                        kind = "MISSING"
                    elif old == new:
                        continue
                    elif old.get("status") == "TRADING" and new.get("status") != "TRADING":
                        kind = "PAUSED_OR_NONTRADING"
                    elif old.get("status") != "TRADING" and new.get("status") == "TRADING":
                        kind = "RESUMED"
                    else:
                        kind = "UPDATED"
                    changes.append((symbol, kind, old, new))
                db.execute(
                    "INSERT INTO tradfi_catalog_snapshots(version,snapshot_hash,observed_at_ms,payload_json) "
                    "VALUES(?,?,?,?)",
                    (version, digest, observed_at_ms, encoded),
                )
                for symbol, kind, old, new in changes:
                    db.execute(
                        "INSERT INTO tradfi_catalog_audit("
                        "version,symbol,change_type,previous_json,current_json,created_at_ms"
                        ") VALUES(?,?,?,?,?,?)",
                        (version, symbol, kind,
                         None if old is None else self._canonical(old),
                         None if new is None else self._canonical(new),
                         observed_at_ms),
                    )
                db.execute("COMMIT")
            except Exception:
                db.execute("ROLLBACK")
                raise
        return {
            "status": "stored", "version": version, "snapshot_hash": digest,
            "changes": [
                {"symbol": symbol, "change_type": kind}
                for symbol, kind, _, _ in changes
            ],
            "automatic_trading_allowed": False,
            "paper_only": True,
        }

    def latest_snapshot(self) -> dict | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT version,snapshot_hash,observed_at_ms,payload_json "
                "FROM tradfi_catalog_snapshots ORDER BY version DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return {
            "version": row["version"], "snapshot_hash": row["snapshot_hash"],
            "observed_at_ms": row["observed_at_ms"],
            "payload": json.loads(row["payload_json"]),
            "paper_only": True,
        }

    def audit_history(self, *, symbol: str | None = None, limit: int = 500) -> list[dict]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        if symbol is not None and (
            not isinstance(symbol, str) or not symbol or symbol != symbol.strip().upper()
        ):
            raise ValueError("symbol is invalid")
        query = (
            "SELECT version,symbol,change_type,previous_json,current_json,created_at_ms "
            "FROM tradfi_catalog_audit "
        )
        params: tuple = ()
        if symbol is not None:
            query += "WHERE symbol=? "
            params = (symbol,)
        query += "ORDER BY version DESC,audit_id DESC LIMIT ?"
        params += (limit,)
        with self._connect() as db:
            rows = db.execute(query, params).fetchall()
        return [{
            "version": row["version"], "symbol": row["symbol"],
            "change_type": row["change_type"],
            "previous": None if row["previous_json"] is None else json.loads(row["previous_json"]),
            "current": None if row["current_json"] is None else json.loads(row["current_json"]),
            "created_at_ms": row["created_at_ms"],
        } for row in rows]
