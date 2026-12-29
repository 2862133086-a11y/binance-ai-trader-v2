#!/usr/bin/env python3
"""Publish a sanitized V3 snapshot to a separate, non-V2.2 public path.

The collector remains private-only. This one-shot publisher reads its private
latest.json, revalidates safety/freshness, builds the allowlisted public schema,
and atomically replaces only altcoin-research-v3.json.
"""
from __future__ import annotations

import json
import os
import pwd
from pathlib import Path
import stat
import tempfile
import time

from backend.market_data.v3_public_snapshot import (
    MAX_PUBLIC_SNAPSHOT_BYTES,
    build_v3_public_snapshot,
)

SOURCE = Path("/var/lib/binance-v3-research/latest.json")
PUBLIC_TARGET = Path("/var/www/paperharbor/research/altcoin-research-v3.json")
MAX_PRIVATE_SOURCE_BYTES = 2 * 1024 * 1024


class PublishBlocked(RuntimeError):
    """Raised when source or destination cannot be proven safe."""


def _read_private_source(path: Path, *, expected_uid: int) -> dict:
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


def publish_v3_snapshot(
    source_path: Path = SOURCE,
    target_path: Path = PUBLIC_TARGET,
    *,
    now_ms: int | None = None,
    expected_source_uid: int | None = None,
) -> dict:
    expected_uid = pwd.getpwnam("binance-v3-research").pw_uid if expected_source_uid is None else expected_source_uid
    source = _read_private_source(Path(source_path), expected_uid=expected_uid)
    now = int(time.time() * 1000) if now_ms is None else now_ms
    # Require every top-level safety gate before creating any public bytes.
    if (source.get("research_only") is not True
            or source.get("trading_enabled") is not False
            or source.get("ranking_enabled") is not False
            or source.get("production_ranking_enabled") is not False
            or source.get("alerts_enabled") is not False
            or source.get("status") != "success"
            or source.get("all_market_cap_mappings_verified") is not True
            or not isinstance(source.get("market_cap_filter"), dict)
            or source["market_cap_filter"].get("status") != "success"
            or source["market_cap_filter"].get("all_market_cap_mappings_verified") is not True
            or not isinstance(source.get("collection"), dict)
            or source["collection"].get("status") != "success"):
        raise PublishBlocked("private V3 snapshot failed publication safety gates")
    public = build_v3_public_snapshot(source, now_ms=now)
    if (public.get("schema_version") != 3 or public.get("model_version") != "3.0"
            or public.get("status") != "success"
            or public.get("trading_enabled") is not False
            or public.get("ranking_enabled") is not False
            or public.get("alerts_enabled") is not False
            or public.get("production_ranking_enabled") is not False):
        raise PublishBlocked("sanitized V3 snapshot failed public safety validation")
    payload = (json.dumps(public, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    _atomic_public_write(Path(target_path), payload)
    return {
        "status": "published",
        "schema_version": 3,
        "candidate_count": public.get("candidate_count", 0),
        "ranking_eligible_count": public.get("ranking_eligible_count", 0),
        "bytes": len(payload),
        "target": Path(target_path).name,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(publish_v3_snapshot(), sort_keys=True))
    except PublishBlocked as exc:
        raise SystemExit(f"V3_PUBLIC_PUBLISH_BLOCKED: {exc}")
