"""Pure validation primitives for bounded backend release archives.

This module deliberately performs no filesystem writes, signature verification,
service management, network access, or deployment actions. Callers must verify
the Ed25519 signature over the returned canonical manifest before trusting it.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

MAX_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_ARTIFACT_BYTES = 60 * 1024 * 1024
MAX_FILES = 10_000
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_PATH_BYTES = 240
CONTRACT = "binance-backend-release-v1"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
TOP_LEVEL = {"manifest.json", "manifest.sig", "backend.tar.gz"}


class ReleaseValidationError(ValueError):
    """Raised when a release envelope, manifest, or artifact is unsafe."""


def _safe_path(value: Any) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ReleaseValidationError("invalid artifact path")
    if len(value.encode("utf-8")) > MAX_PATH_BYTES or "\\" in value:
        raise ReleaseValidationError("invalid artifact path")
    path = PurePosixPath(value)
    if path.is_absolute() or ":" in value or any(p in ("", ".", "..") for p in value.split("/")):
        raise ReleaseValidationError("unsafe artifact path")
    if path.as_posix() != value or value.endswith("/"):
        raise ReleaseValidationError("non-canonical artifact path")
    lowered = value.lower()
    parts = lowered.split("/")
    if any(part.startswith(".env") for part in parts):
        raise ReleaseValidationError("runtime environment files are forbidden")
    if lowered.endswith((".pem", ".key", ".p12", ".pfx", ".sqlite", ".sqlite3", ".db")):
        raise ReleaseValidationError("secret or runtime data file is forbidden")
    if any(part in {"venv", ".venv", "__pycache__", "logs", "data", "runtime"} for part in parts):
        raise ReleaseValidationError("runtime data and generated directories are forbidden")
    return value


def read_bundle(bundle_bytes: bytes) -> tuple[bytes, bytes, bytes]:
    """Read exactly three regular envelope members without extracting to disk."""
    if not isinstance(bundle_bytes, bytes) or not bundle_bytes or len(bundle_bytes) > MAX_BUNDLE_BYTES:
        raise ReleaseValidationError("bundle size is invalid")
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle_bytes), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) != 3 or {m.name for m in members} != TOP_LEVEL:
                raise ReleaseValidationError("bundle must contain exactly three expected entries")
            parts: dict[str, bytes] = {}
            for member in members:
                if not member.isfile() or member.issym() or member.islnk() or member.size < 0:
                    raise ReleaseValidationError("bundle entries must be regular files")
                if member.size > MAX_ARTIFACT_BYTES:
                    raise ReleaseValidationError("bundle member exceeds size limit")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ReleaseValidationError("bundle member cannot be read")
                data = stream.read(member.size + 1)
                if len(data) != member.size:
                    raise ReleaseValidationError("bundle member size mismatch")
                parts[member.name] = data
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ReleaseValidationError("invalid bundle archive") from exc
    if len(parts["manifest.sig"]) != 64:
        raise ReleaseValidationError("Ed25519 signature must be exactly 64 bytes")
    if len(parts["manifest.json"]) > 64 * 1024:
        raise ReleaseValidationError("manifest exceeds size limit")
    if len(parts["backend.tar.gz"]) > MAX_ARTIFACT_BYTES:
        raise ReleaseValidationError("backend artifact exceeds size limit")
    return parts["manifest.json"], parts["manifest.sig"], parts["backend.tar.gz"]


def validate_manifest(manifest_bytes: bytes, artifact: bytes) -> dict[str, Any]:
    """Validate canonical metadata and the compressed artifact digest."""
    try:
        manifest = json.loads(manifest_bytes)
    except (TypeError, ValueError, UnicodeDecodeError) as exc:
        raise ReleaseValidationError("manifest is not valid JSON") from exc
    if not isinstance(manifest, dict):
        raise ReleaseValidationError("manifest must be an object")
    required = {
        "artifact_sha256", "build_timestamp", "commit_sha", "contract",
        "file_count", "files", "run_id", "total_bytes",
    }
    if set(manifest) != required:
        raise ReleaseValidationError("manifest fields do not match contract")
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    if canonical != manifest_bytes:
        raise ReleaseValidationError("manifest JSON is not canonical")
    if manifest["contract"] != CONTRACT:
        raise ReleaseValidationError("unsupported deployment contract")
    if not isinstance(manifest["commit_sha"], str) or not COMMIT_RE.fullmatch(manifest["commit_sha"]):
        raise ReleaseValidationError("invalid commit identity")
    for field in ("run_id", "file_count", "total_bytes"):
        value = manifest[field]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ReleaseValidationError("invalid numeric manifest field")
    if manifest["run_id"] <= 0 or manifest["file_count"] <= 0 or manifest["file_count"] > MAX_FILES:
        raise ReleaseValidationError("manifest count is outside limits")
    timestamp = manifest["build_timestamp"]
    if not isinstance(timestamp, str):
        raise ReleaseValidationError("invalid build timestamp")
    try:
        parsed = datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise ReleaseValidationError("invalid build timestamp") from exc
    if parsed.strftime("%Y-%m-%dT%H:%M:%SZ") != timestamp:
        raise ReleaseValidationError("non-canonical build timestamp")
    digest = manifest["artifact_sha256"]
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise ReleaseValidationError("invalid artifact digest")
    if not isinstance(artifact, bytes) or len(artifact) > MAX_ARTIFACT_BYTES:
        raise ReleaseValidationError("artifact size is invalid")
    if hashlib.sha256(artifact).hexdigest() != digest:
        raise ReleaseValidationError("artifact digest mismatch")
    files = manifest["files"]
    if not isinstance(files, list) or len(files) != manifest["file_count"]:
        raise ReleaseValidationError("file inventory count mismatch")
    seen: set[str] = set()
    total = 0
    previous = ""
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != {"path", "sha256", "size"}:
            raise ReleaseValidationError("invalid file inventory entry")
        name = _safe_path(entry["path"])
        if name in seen or (previous and name <= previous):
            raise ReleaseValidationError("file inventory must be unique and sorted")
        parents = PurePosixPath(name).parents
        if any(parent.as_posix() in seen for parent in parents if parent.as_posix() != "."):
            raise ReleaseValidationError("file and directory path collision")
        seen.add(name)
        previous = name
        size = entry["size"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_FILE_BYTES:
            raise ReleaseValidationError("file size is outside limits")
        if not isinstance(entry["sha256"], str) or not SHA256_RE.fullmatch(entry["sha256"]):
            raise ReleaseValidationError("invalid file digest")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ReleaseValidationError("total uncompressed size exceeds limit")
    if total != manifest["total_bytes"]:
        raise ReleaseValidationError("manifest total size mismatch")
    return manifest


def validate_artifact(artifact: bytes, manifest: dict[str, Any]) -> None:
    """Stream-check gzip tar members against the signed inventory; never extract."""
    expected = {entry["path"]: entry for entry in manifest["files"]}
    seen: set[str] = set()
    directories: set[str] = set()
    total = 0
    try:
        with tarfile.open(fileobj=io.BytesIO(artifact), mode="r|gz") as archive:
            for member in archive:
                if member.isdir():
                    directory = member.name.rstrip("/")
                    if not directory:
                        raise ReleaseValidationError("invalid directory entry")
                    _safe_directory(directory)
                    if directory in expected or directory in seen:
                        raise ReleaseValidationError("directory collides with a file path")
                    directories.add(directory)
                    continue
                if not member.isfile() or member.issym() or member.islnk() or getattr(member, "sparse", None):
                    raise ReleaseValidationError("artifact contains a non-regular entry")
                name = _safe_path(member.name)
                if name in seen or name not in expected:
                    raise ReleaseValidationError("artifact has duplicate or unlisted file")
                if any(parent.as_posix() in seen for parent in PurePosixPath(name).parents if parent.as_posix() != "."):
                    raise ReleaseValidationError("artifact file and directory path collision")
                if any(name.startswith(directory + "/") is False and directory.startswith(name + "/") for directory in directories):
                    raise ReleaseValidationError("artifact file and directory path collision")
                record = expected[name]
                if member.size != record["size"]:
                    raise ReleaseValidationError("artifact file size mismatch")
                stream = archive.extractfile(member)
                if stream is None:
                    raise ReleaseValidationError("artifact member cannot be read")
                digest = hashlib.sha256()
                remaining = member.size
                while remaining:
                    chunk = stream.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise ReleaseValidationError("truncated artifact member")
                    digest.update(chunk)
                    remaining -= len(chunk)
                    total += len(chunk)
                    if total > MAX_TOTAL_BYTES:
                        raise ReleaseValidationError("artifact expands beyond total size limit")
                if digest.hexdigest() != record["sha256"]:
                    raise ReleaseValidationError("artifact file digest mismatch")
                seen.add(name)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise ReleaseValidationError("invalid compressed backend artifact") from exc
    if seen != set(expected) or total != manifest["total_bytes"]:
        raise ReleaseValidationError("artifact inventory does not match manifest")


def _safe_directory(name: str) -> None:
    if not isinstance(name, str) or "\x00" in name or "\\" in name:
        raise ReleaseValidationError("invalid artifact directory")
    path = PurePosixPath(name)
    if path.is_absolute() or ":" in name or any(p in ("", ".", "..") for p in name.split("/")):
        raise ReleaseValidationError("unsafe artifact directory")
    if len(name.encode("utf-8")) > MAX_PATH_BYTES:
        raise ReleaseValidationError("artifact directory path too long")
