"""Append-only persistence for normalized research-only flow observations.

This store accepts already-normalized records only. It never fetches provider
APIs, emits strategy signals, or authorizes trading.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit


ALLOWED_SOURCES = {
    "binance_futures_force_order", "etherscan_v2", "tronscan",
    "mempool_space", "glassnode", "whale_alert",
    "binance_agg_trade", "binance_force_order", "etherscan_transaction",
}
ALLOWED_RECORD_TYPES = {
    "onchain_transfer", "onchain_metric", "wallet_attribution",
    "large_trade", "liquidation", "liquidation_snapshot",
}


class ResearchFlowObservationStore:
    def __init__(self, database_path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a valid path")
        self.database_path = str(database_path)
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS research_flow_observations (
                    source_id TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    record_type TEXT NOT NULL,
                    observed_at_ms INTEGER NOT NULL,
                    event_time_ms INTEGER,
                    payload_hash TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY(source_id, record_id)
                );
                CREATE INDEX IF NOT EXISTS research_flow_observations_time_idx
                    ON research_flow_observations(observed_at_ms, source_id);
                CREATE INDEX IF NOT EXISTS research_flow_observations_type_idx
                    ON research_flow_observations(record_type, observed_at_ms);
                CREATE TRIGGER IF NOT EXISTS research_flow_no_update
                BEFORE UPDATE ON research_flow_observations BEGIN
                    SELECT RAISE(ABORT, 'research flow observations are immutable');
                END;
                CREATE TRIGGER IF NOT EXISTS research_flow_no_delete
                BEFORE DELETE ON research_flow_observations BEGIN
                    SELECT RAISE(ABORT, 'research flow observations are immutable');
                END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=30000")
        return db

    @staticmethod
    def _identity(record):
        if not isinstance(record, dict):
            raise ValueError("normalized record must be an object")
        if record.get("research_only") is not True or record.get("trading_authorized") is not False:
            raise ValueError("only explicitly research-only, non-authorizing records may be stored")
        source_id = record.get("source_id", record.get("source"))
        record_id = record.get("record_id", record.get("observation_id"))
        record_type = record.get("record_type", record.get("kind"))
        observed = record.get("observed_at_ms")
        event_time = record.get("event_time_ms", record.get("block_time_ms"))
        if source_id not in ALLOWED_SOURCES:
            raise ValueError("record source identifier is not allowlisted")
        if not isinstance(record_id, str) or not record_id.strip() or len(record_id) > 128:
            raise ValueError("record identifier is invalid")
        if record_type not in ALLOWED_RECORD_TYPES:
            raise ValueError("record type is not allowlisted")
        source_url = record.get("source_url")
        source_domain = record.get("source_domain")
        if not isinstance(source_url, str) or not isinstance(source_domain, str):
            raise ValueError("record provenance is missing")
        parsed = urlsplit(source_url)
        host = (parsed.hostname or "").lower()
        domain = source_domain.lower()
        if (parsed.scheme != "https" or not host
                or (host != domain and not host.endswith("." + domain))):
            raise ValueError("record provenance host does not match normalized source domain")
        if isinstance(observed, bool) or not isinstance(observed, int) or observed <= 0:
            raise ValueError("record observation timestamp is invalid")
        if event_time is not None and (
            isinstance(event_time, bool) or not isinstance(event_time, int) or event_time <= 0
        ):
            raise ValueError("record event timestamp is invalid")
        payload = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        return source_id, record_id, record_type, observed, event_time, digest, payload

    def append(self, record):
        source_id, record_id, record_type, observed, event_time, digest, payload = self._identity(record)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT payload_hash FROM research_flow_observations WHERE source_id=? AND record_id=?",
                (source_id, record_id),
            ).fetchone()
            if existing is not None:
                db.commit()
                if existing["payload_hash"] == digest:
                    return {"status": "duplicate", "idempotent": True,
                            "source_id": source_id, "record_id": record_id}
                raise ValueError("research record identifier conflicts with an existing payload")
            db.execute(
                """INSERT INTO research_flow_observations
                   (source_id,record_id,record_type,observed_at_ms,event_time_ms,payload_hash,payload_json)
                   VALUES(?,?,?,?,?,?,?)""",
                (source_id, record_id, record_type, observed, event_time, digest, payload),
            )
            db.commit()
        return {"status": "stored", "idempotent": False,
                "source_id": source_id, "record_id": record_id}

    def query(self, *, record_type=None, since_ms=None, limit=500):
        if record_type is not None and (
            not isinstance(record_type, str) or not record_type.strip() or len(record_type) > 80
        ):
            raise ValueError("record_type is invalid")
        if since_ms is not None and (
            isinstance(since_ms, bool) or not isinstance(since_ms, int) or since_ms < 0
        ):
            raise ValueError("since_ms is invalid")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit must be between 1 and 5000")
        clauses, params = [], []
        if record_type is not None:
            clauses.append("record_type=?")
            params.append(record_type)
        if since_ms is not None:
            clauses.append("observed_at_ms>=?")
            params.append(since_ms)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._connect() as db:
            rows = db.execute(
                "SELECT payload_json FROM research_flow_observations" + where
                + " ORDER BY observed_at_ms,source_id,record_id LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]
