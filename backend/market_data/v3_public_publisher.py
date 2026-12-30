#!/usr/bin/env python3
"""Publish a pre-sanitized V3 stage snapshot to its dedicated public path."""
from __future__ import annotations

import json
import os
import pwd
import re
from pathlib import Path
import stat
import tempfile
import time

from .v3_public_snapshot import (
    DIRECTION_FIELDS, MAX_PUBLIC_SNAPSHOT_BYTES, PUBLIC_METRICS, PUBLIC_SCORE_FIELDS,
)

SOURCE = Path("/var/lib/binance-v3-publish-input/altcoin-research-v3.json")
PUBLIC_TARGET = Path("/var/www/paperharbor/research/v3/altcoin-research-v3.json")
MAX_PRIVATE_SOURCE_BYTES = MAX_PUBLIC_SNAPSHOT_BYTES


class PublishBlocked(RuntimeError):
    """Raised when source or destination cannot be proven safe."""


def _read_stage_source(path: Path, *, expected_uid: int) -> dict:
    try:
        before = os.lstat(path)
    except OSError as exc:
        raise PublishBlocked("private V3 snapshot is unavailable") from exc
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or before.st_size <= 0 or before.st_size > MAX_PRIVATE_SOURCE_BYTES
            or before.st_mode & 0o022
            or before.st_uid != expected_uid):
        raise PublishBlocked("private V3 snapshot metadata is unsafe")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise PublishBlocked("private V3 snapshot cannot be opened safely") from exc
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise PublishBlocked("private V3 snapshot changed while opening")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PRIVATE_SOURCE_BYTES:
                raise PublishBlocked("private V3 snapshot exceeds size limit")
            chunks.append(chunk)
        after = os.fstat(fd)
        if ((after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                != (opened.st_dev, opened.st_ino, opened.st_size, opened.st_mtime_ns)
                or total != opened.st_size):
            raise PublishBlocked("private V3 snapshot changed while reading")
    finally:
        os.close(fd)
    try:
        value = json.loads(b"".join(chunks), parse_constant=lambda _x: (_ for _ in ()).throw(ValueError()))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise PublishBlocked("private V3 snapshot is not valid strict JSON") from exc
    if not isinstance(value, dict):
        raise PublishBlocked("private V3 snapshot root must be an object")
    return value


def _atomic_public_write(target: Path, payload: bytes) -> None:
    if target.name != "altcoin-research-v3.json":
        raise PublishBlocked("publisher target is not the dedicated V3 public file")
    parent = target.parent
    try:
        parent_info = os.lstat(parent)
        current = Path(parent.anchor)
        for component in parent.parts[1:]:
            current = current / component
            component_info = os.lstat(current)
            if stat.S_ISLNK(component_info.st_mode):
                raise PublishBlocked("V3 public path contains a symlink")
        if not stat.S_ISDIR(parent_info.st_mode):
            raise PublishBlocked("V3 public research directory is unsafe")
    except PublishBlocked:
        raise
    except OSError as exc:
        raise PublishBlocked("V3 public research directory is unavailable") from exc
    if len(payload) > MAX_PUBLIC_SNAPSHOT_BYTES:
        raise PublishBlocked("public V3 snapshot exceeds size limit")
    try:
        existing = os.lstat(target)
    except FileNotFoundError:
        existing = None
    except OSError as exc:
        raise PublishBlocked("existing V3 public target cannot be inspected") from exc
    if existing is not None and (
        not stat.S_ISREG(existing.st_mode) or existing.st_nlink != 1
    ):
        raise PublishBlocked("existing V3 public target is not a regular file")
    fd = -1
    temp_name = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=".altcoin-research-v3.", dir=parent)
        with os.fdopen(fd, "wb", closefd=True) as stream:
            fd = -1
            stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), 0o644)
            os.fsync(stream.fileno())
        current_parent = os.lstat(parent)
        if (current_parent.st_dev, current_parent.st_ino) != (parent_info.st_dev, parent_info.st_ino):
            raise PublishBlocked("V3 public directory changed during publish")
        os.replace(temp_name, target)
        temp_name = None
        dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except PublishBlocked:
        raise
    except OSError as exc:
        raise PublishBlocked("atomic V3 public snapshot write failed") from exc
    finally:
        if fd >= 0:
            os.close(fd)
        if temp_name is not None:
            try:
                os.unlink(temp_name)
            except OSError:
                pass


def _validate_stage_snapshot(source: dict, *, now_ms: int) -> None:
    required = {
        "schema_version", "model_version", "status", "scanned_at",
        "generated_at_ms", "snapshot_age_ms", "candidate_count",
        "result_count", "ranking_eligible_count", "watchlist_count",
        "excluded_count", "research_only", "trading_enabled",
        "ranking_enabled", "production_ranking_enabled", "alerts_enabled",
        "results",
    }
    if set(source) != required:
        raise PublishBlocked("staged V3 snapshot fields are not allowlisted")
    generated = source.get("generated_at_ms")
    if (source.get("schema_version") != 3 or source.get("model_version") != "3.0"
            or source.get("status") != "success"
            or not isinstance(generated, (int, float)) or isinstance(generated, bool)
            or not 0 <= now_ms - generated <= 600_000
            or not isinstance(source.get("snapshot_age_ms"), (int, float))
            or isinstance(source.get("snapshot_age_ms"), bool)
            or not 0 <= source["snapshot_age_ms"] <= 600_000
            or source["snapshot_age_ms"] > now_ms - generated
            or source.get("research_only") is not True
            or source.get("trading_enabled") is not False
            or source.get("ranking_enabled") is not False
            or source.get("production_ranking_enabled") is not False
            or source.get("alerts_enabled") is not False):
        raise PublishBlocked("staged V3 snapshot failed freshness or safety gates")
    rows = source.get("results")
    if not isinstance(rows, list) or len(rows) > 20 or source.get("result_count") != len(rows):
        raise PublishBlocked("staged V3 result collection is invalid")
    if (not isinstance(source.get("candidate_count"), int)
            or isinstance(source.get("candidate_count"), bool)
            or not len(rows) <= source["candidate_count"] <= 20):
        raise PublishBlocked("staged V3 candidate count is inconsistent")
    row_fields = {
        "symbol", "status", "market_cap", "market", "metrics",
        "data_quality", "score", "direction", "admission", "shadow_eligible",
    }
    nested_fields = {
        "market_cap": {"mapping_status", "rank", "snapshot_as_of_ms", "verified_top10_exclusion"},
        "market": {"last_price", "price_change_24h_percent", "quote_volume_24h_usdt"},
        "data_quality": {"passed", "status", "failures", "warnings"},
    }
    for row in rows:
        if not isinstance(row, dict) or set(row) != row_fields:
            raise PublishBlocked("staged V3 row fields are not allowlisted")
        if not isinstance(row.get("symbol"), str) or not re.fullmatch(r"[A-Z0-9]{1,26}USDT", row["symbol"]):
            raise PublishBlocked("staged V3 row symbol is invalid")
        for key, allowed in nested_fields.items():
            value = row.get(key)
            if not isinstance(value, dict) or set(value) != allowed:
                raise PublishBlocked("staged V3 nested fields are not allowlisted")
        if not isinstance(row.get("metrics"), dict) or not isinstance(row.get("score"), dict) or not isinstance(row.get("direction"), dict):
            raise PublishBlocked("staged V3 row payload types are invalid")
        mapping_status = row["market_cap"].get("mapping_status")
        if mapping_status == "verified":
            if row["market_cap"].get("verified_top10_exclusion") is not True:
                raise PublishBlocked("verified V3 row lacks Top-10 exclusion proof")
        else:
            # Preserve an explicitly blocked row for transparency, but never
            # publish an unverified identity as a usable/scored candidate.
            # The runtime must have failed closed before scoring this symbol.
            if (mapping_status not in {"unverified", "missing", "unmapped", "ambiguous", "unknown"}
                    or row.get("status") != "blocked"
                    or row["market_cap"].get("verified_top10_exclusion") is not False
                    or row["score"].get("status") != "blocked"
                    or row["score"].get("ranking_eligible") is not False
                    or row.get("shadow_eligible") is not False
                    or row.get("admission") != "incomplete"):
                raise PublishBlocked("unverified V3 row is not explicitly fail-closed")
    expected_ranked = sum(row["score"].get("ranking_eligible") is True for row in rows)
    expected_watchlist = sum(row.get("admission") == "watchlist" for row in rows)
    expected_excluded = sum(row.get("admission") == "excluded" for row in rows)
    if (source.get("ranking_eligible_count") != expected_ranked
            or source.get("watchlist_count") != expected_watchlist
            or source.get("excluded_count") != expected_excluded):
        raise PublishBlocked("staged V3 summary counts are inconsistent")


def publish_v3_snapshot(
    source_path: Path = SOURCE,
    target_path: Path = PUBLIC_TARGET,
    *,
    now_ms: int | None = None,
    expected_source_uid: int | None = None,
) -> dict:
    expected_uid = pwd.getpwnam("binance-v3-research").pw_uid if expected_source_uid is None else expected_source_uid
    source = _read_stage_source(Path(source_path), expected_uid=expected_uid)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    _validate_stage_snapshot(source, now_ms=now)
    payload = (json.dumps(source, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    _atomic_public_write(Path(target_path), payload)
    return {
        "status": "published",
        "schema_version": 3,
        "candidate_count": source.get("candidate_count", 0),
        "ranking_eligible_count": source.get("ranking_eligible_count", 0),
        "bytes": len(payload),
        "target": Path(target_path).name,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(publish_v3_snapshot(), sort_keys=True))
    except PublishBlocked as exc:
        raise SystemExit(f"V3_PUBLIC_PUBLISH_BLOCKED: {exc}")
