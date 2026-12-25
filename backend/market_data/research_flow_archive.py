"""Append-only two-year SQLite archive for normalized research flow observations."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from backend.market_data.research_flow_sources import source_catalog
from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE, activity_lease, retention_guard,
)

RETENTION_MS = 2 * 365 * 24 * 60 * 60 * 1000
_RECORD_TYPES = {
    "onchain_transfer", "onchain_metric", "wallet_attribution",
    "liquidation_snapshot",
}
_ALLOWED_RECORD_SOURCES = {
    "onchain_transfer": {"etherscan_v2", "tronscan", "mempool_space", "whale_alert"},
    "onchain_metric": {"glassnode"},
    "wallet_attribution": {"whale_alert"},
    "liquidation_snapshot": {"binance_futures_force_order"},
}
_SECRET_FIELDS = {
    "api_key", "apikey", "api_secret", "secret", "authorization",
    "access_token", "refresh_token", "password",
}


def _contains_secret_field(value):
    if isinstance(value, dict):
        return any(
            str(key).strip().lower() in _SECRET_FIELDS
            or _contains_secret_field(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret_field(item) for item in value)
    return False


class ResearchFlowArchiveStore:
    """Persist only normalized research records; no strategy/order integration."""

    def __init__(self, database_path="data/research_flow_archive.sqlite3", *,
                 activity_lock_database=DEFAULT_ACTIVITY_LOCK_DATABASE, clock_ms=None):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path invalid")
        self.path = str(database_path)
        if self.path == ":memory:":
            raise ValueError("research-flow archive requires a persistent database path")
        self.activity_lock_database = str(activity_lock_database)
        if not self.activity_lock_database.strip():
            raise ValueError("activity_lock_database invalid")
        self.clock_ms = clock_ms or (lambda: int(time.time() * 1000))
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS research_flow_records (
                record_id TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                record_type TEXT NOT NULL,
                source_id TEXT NOT NULL,
                event_time_ms INTEGER NOT NULL,
                observed_at_ms INTEGER NOT NULL,
                payload_json TEXT NOT NULL,
                archived_at_ms INTEGER NOT NULL,
                PRIMARY KEY(record_id,payload_sha256)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_research_flow_time
                ON research_flow_records(event_time_ms)""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_research_flow_type_time
                ON research_flow_records(record_type,event_time_ms)""")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        if self.path != ":memory:":
            db.execute("PRAGMA journal_mode=WAL")
        return db

    @staticmethod
    def _event_time(record):
        record_type = record["record_type"]
        if record_type == "onchain_transfer":
            return record.get("block_time_ms")
        if record_type == "onchain_metric":
            return record.get("period_end_ms")
        if record_type == "wallet_attribution":
            return record.get("label_as_of_ms")
        if record_type == "liquidation_snapshot":
            return record.get("event_time_ms")
        return None

    def append(self, record):
        if not isinstance(record, dict):
            raise ValueError("normalized research record required")
        if record.get("record_type") not in _RECORD_TYPES:
            raise ValueError("unsupported research record type")
        if record.get("research_only") is not True or record.get("trading_authorized") is not False:
            raise ValueError("only explicitly research-only records may be archived")
        if _contains_secret_field(record):
            raise ValueError("secret-like fields are forbidden in research archives")
        record_id = record.get("record_id")
        source_id = record.get("source_id")
        event_time = self._event_time(record)
        observed = record.get("observed_at_ms")
        if not isinstance(record_id, str) or not re.fullmatch(r"[a-f0-9]{64}", record_id):
            raise ValueError("record_id invalid")
        if (not isinstance(source_id, str) or source_id not in
                _ALLOWED_RECORD_SOURCES[record["record_type"]]):
            raise ValueError("source is not allowlisted for this record type")
        policy = source_catalog()[source_id]
        if record.get("source_domain") != policy["domain"]:
            raise ValueError("source domain does not match allowlist")
        source_url = record.get("source_url")
        parts = urlsplit(source_url) if isinstance(source_url, str) else None
        if (parts is None or parts.scheme != "https" or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment or parts.port not in {None, 443}
                or (parts.hostname.lower() != policy["domain"]
                    and not parts.hostname.lower().endswith("." + policy["domain"]))):
            raise ValueError("source URL is not sanitized or allowlisted")
        for value, name in ((event_time, "event_time_ms"), (observed, "observed_at_ms")):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} invalid")
        now = self.clock_ms()
        if isinstance(now, bool) or not isinstance(now, int) or now <= 0:
            raise ValueError("archive clock invalid")
        if observed > now + 5_000 or event_time > observed + 5_000:
            raise ValueError("research record timestamps are future-dated")
        payload = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        with activity_lease(self.activity_lock_database, "research-flow-archive-write"):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute("""SELECT 1 FROM research_flow_records
                    WHERE record_id=? AND payload_sha256=?""",
                    (record_id, digest)).fetchone()
                if existing:
                    db.commit()
                    return {"status": "duplicate", "record_id": record_id, "inserted": False}
                db.execute("""INSERT INTO research_flow_records
                    (record_id,payload_sha256,record_type,source_id,event_time_ms,
                     observed_at_ms,payload_json,archived_at_ms)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (record_id, digest, record["record_type"], source_id,
                     event_time, observed, payload, now))
                db.commit()
        return {"status": "inserted", "record_id": record_id,
                "inserted": True, "payload_sha256": digest}

    def query(self, *, record_type=None, source_id=None, start_time_ms=None,
              end_time_ms=None, limit=10_000):
        if record_type is not None and (
            not isinstance(record_type, str) or record_type not in _RECORD_TYPES
        ):
            raise ValueError("record_type invalid")
        if source_id is not None and (not isinstance(source_id, str) or not source_id.strip()):
            raise ValueError("source_id invalid")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100_000:
            raise ValueError("limit invalid")
        clauses, params = [], []
        for field, value in (("record_type", record_type), ("source_id", source_id)):
            if value is not None:
                clauses.append(f"{field}=?")
                params.append(value)
        for value, operator in ((start_time_ms, ">="), (end_time_ms, "<=")):
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError("event_time_ms range invalid")
                clauses.append(f"event_time_ms {operator} ?")
                params.append(value)
        if start_time_ms is not None and end_time_ms is not None and start_time_ms > end_time_ms:
            raise ValueError("start_time_ms cannot be after end_time_ms")
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with activity_lease(self.activity_lock_database, "research-flow-archive-read"):
            with self._connect() as db:
                rows = db.execute(
                    f"SELECT payload_json FROM research_flow_records{where} ORDER BY event_time_ms DESC,observed_at_ms DESC LIMIT ?",
                    (*params, limit),
                ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def prune_before(self, cutoff_ms=None, *, guard_held=False):
        cutoff = two_year_cutoff_ms(self.clock_ms()) if cutoff_ms is None else cutoff_ms
        if isinstance(cutoff, bool) or not isinstance(cutoff, int) or cutoff < 0:
            raise ValueError("cutoff_ms invalid")
        if not isinstance(guard_held, bool):
            raise ValueError("guard_held must be boolean")
        if guard_held:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                cursor = db.execute(
                    "DELETE FROM research_flow_records WHERE event_time_ms < ?",
                    (cutoff,),
                )
                deleted = cursor.rowcount
                db.commit()
            return deleted
        with retention_guard(self.activity_lock_database):
            return self.prune_before(cutoff, guard_held=True)

    def verify_integrity(self):
        errors = []
        with self._connect() as db:
            rows = db.execute("SELECT * FROM research_flow_records").fetchall()
        for row in rows:
            digest = hashlib.sha256(row["payload_json"].encode("utf-8")).hexdigest()
            if digest != row["payload_sha256"]:
                errors.append(f"checksum:{row['record_id']}")
                continue
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError):
                errors.append(f"json:{row['record_id']}")
                continue
            record_type = payload.get("record_type")
            source_id = payload.get("source_id")
            policy = source_catalog().get(source_id) if isinstance(source_id, str) else None
            source_url = payload.get("source_url")
            parts = urlsplit(source_url) if isinstance(source_url, str) else None
            provenance_valid = (
                isinstance(record_type, str) and record_type in _RECORD_TYPES
                and isinstance(source_id, str)
                and source_id in _ALLOWED_RECORD_SOURCES.get(record_type, set())
                and policy is not None
                and payload.get("source_domain") == policy["domain"]
                and parts is not None and parts.scheme == "https"
                and parts.hostname is not None and not parts.query and not parts.fragment
                and parts.username is None and parts.password is None
                and parts.port in {None, 443}
                and (parts.hostname.lower() == policy["domain"]
                     or parts.hostname.lower().endswith("." + policy["domain"]))
            )
            if (payload.get("research_only") is not True
                    or payload.get("trading_authorized") is not False
                    or not isinstance(payload.get("record_id"), str)
                    or not re.fullmatch(r"[a-f0-9]{64}", payload.get("record_id", ""))
                    or payload.get("record_id") != row["record_id"]
                    or payload.get("record_type") != row["record_type"]
                    or payload.get("source_id") != row["source_id"]
                    or self._event_time(payload) != row["event_time_ms"]
                    or payload.get("observed_at_ms") != row["observed_at_ms"]
                    or _contains_secret_field(payload)
                    or not provenance_valid):
                errors.append(f"policy:{row['record_id']}")
        return {"valid": not errors, "records": len(rows), "errors": errors}
