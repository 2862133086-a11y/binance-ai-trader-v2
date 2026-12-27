"""Fail-closed verifier for isolated backend release bundles.

This module validates bytes only. It never extracts files, writes to disk, or
performs deployment actions. Signatures are verified directly with a trusted Ed25519 public key.
"""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

MAX_BUNDLE = 64 * 1024 * 1024
MAX_ARTIFACT = 48 * 1024 * 1024
MAX_FILES = 2000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_TAR_OVERHEAD = 4 * 1024 * 1024
MAX_INNER_TAR_BYTES = MAX_TOTAL_BYTES + MAX_TAR_OVERHEAD
CONTRACT = "binance-backend-release-v1"
ENVELOPE = {"manifest.json", "manifest.sig", "backend.tar.gz"}
HEX64 = re.compile(r"^[a-f0-9]{64}$")
COMMIT = re.compile(r"^[a-f0-9]{40}$")


class BundleError(ValueError):
    """The release bundle is malformed or violates a security limit."""


@dataclass(frozen=True)
class VerifiedFile:
    path: str
    size: int
    sha256: str


@dataclass(frozen=True)
class VerifiedBundle:
    manifest: dict
    files: tuple[VerifiedFile, ...]


def canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _safe_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 240:
        raise BundleError("invalid archive path")
    if "\x00" in name or "\\" in name or name.startswith("/"):
        raise BundleError("unsafe archive path")
    path = PurePosixPath(name)
    if any(part in ("", ".", "..") for part in path.parts) or path.as_posix() != name:
        raise BundleError("non-canonical archive path")
    if ":" in path.parts[0]:
        raise BundleError("drive-like archive path")
    return name


def _read_tar_members(
    data: bytes, *, compressed: bool, allowed_count: int, allow_directories: bool = True,
    max_file_bytes: int = MAX_FILE_BYTES,
):
    # Bound decompression while it happens, not after tarfile has consumed a
    # potentially enormous gzip stream.
    if compressed:
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as stream:
                tar_bytes = stream.read(MAX_INNER_TAR_BYTES + 1)
        except (OSError, EOFError, zlib.error) as exc:
            raise BundleError("invalid compressed tar archive") from exc
        if len(tar_bytes) > MAX_INNER_TAR_BYTES:
            raise BundleError("decompressed archive size limit exceeded")
        source = io.BytesIO(tar_bytes)
    else:
        source = io.BytesIO(data)
    try:
        archive = tarfile.open(fileobj=source, mode="r:")
    except (tarfile.TarError, OSError) as exc:
        raise BundleError("invalid tar archive") from exc
    with archive:
        seen: set[str] = set()
        directories: set[str] = set()
        files: dict[str, bytes] = {}
        total = 0
        member_count = 0
        for member in archive:
            member_count += 1
            if member_count > allowed_count:
                raise BundleError("too many archive members")
            raw_name = member.name.rstrip("/") if member.isdir() else member.name
            name = _safe_name(raw_name)
            if name in seen:
                raise BundleError("duplicate archive member")
            seen.add(name)
            if member.isdir():
                if not allow_directories:
                    raise BundleError("unexpected directory in bundle envelope")
                directories.add(name.rstrip("/"))
                continue
            if not member.isreg() or member.issparse():
                raise BundleError("non-regular archive member")
            if member.size < 0 or member.size > max_file_bytes:
                raise BundleError("file size limit exceeded")
            total += member.size
            if total > MAX_TOTAL_BYTES:
                raise BundleError("archive total size limit exceeded")
            stream = archive.extractfile(member)
            if stream is None:
                raise BundleError("unreadable archive member")
            content = stream.read(member.size + 1)
            if len(content) != member.size:
                raise BundleError("truncated or oversized archive member")
            files[name] = content
        names = set(files)
        if names & directories:
            raise BundleError("file/directory path collision")
        for name in names:
            parts = PurePosixPath(name).parts
            for index in range(1, len(parts)):
                parent = PurePosixPath(*parts[:index]).as_posix()
                if parent in names or parent in directories:
                    raise BundleError("file/directory path collision")
        return files

def verify_bundle(bundle: bytes, public_key: bytes) -> VerifiedBundle:
    """Verify a bounded bundle using a raw 32-byte Ed25519 public key."""
    if not isinstance(bundle, bytes) or not bundle or len(bundle) > MAX_BUNDLE:
        raise BundleError("bundle size invalid")
    envelope = _read_tar_members(
        bundle, compressed=False, allowed_count=3, allow_directories=False,
        max_file_bytes=MAX_ARTIFACT,
    )
    if set(envelope) != ENVELOPE:
        raise BundleError("unexpected bundle envelope")
    manifest_bytes = envelope["manifest.json"]
    signature = envelope["manifest.sig"]
    artifact = envelope["backend.tar.gz"]
    if len(manifest_bytes) > 128 * 1024 or len(signature) != 64 or len(artifact) > MAX_ARTIFACT:
        raise BundleError("envelope member size invalid")
    if not isinstance(public_key, bytes) or len(public_key) != 32:
        raise BundleError("Ed25519 public key must be exactly 32 bytes")
    try:
        Ed25519PublicKey.from_public_bytes(public_key).verify(signature, manifest_bytes)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise BundleError("signature verification failed") from exc
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BundleError("manifest is not valid UTF-8 JSON") from exc
    if not isinstance(manifest, dict) or canonical_json(manifest) != manifest_bytes:
        raise BundleError("manifest is not canonical JSON")
    required = {"schema", "commit", "workflow_run_id", "built_at", "artifact_sha256", "file_count", "total_bytes", "files"}
    if set(manifest) != required or manifest["schema"] != CONTRACT:
        raise BundleError("manifest schema mismatch")
    if not isinstance(manifest["commit"], str) or not COMMIT.fullmatch(manifest["commit"]):
        raise BundleError("invalid commit")
    run_id = manifest["workflow_run_id"]
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise BundleError("invalid workflow run id")
    try:
        stamp = datetime.fromisoformat(manifest["built_at"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or not manifest["built_at"].endswith("Z"):
            raise ValueError
    except (AttributeError, TypeError, ValueError) as exc:
        raise BundleError("invalid UTC build timestamp") from exc
    if not isinstance(manifest["artifact_sha256"], str) or not HEX64.fullmatch(manifest["artifact_sha256"]):
        raise BundleError("invalid artifact digest")
    if hashlib.sha256(artifact).hexdigest() != manifest["artifact_sha256"]:
        raise BundleError("artifact digest mismatch")
    if not isinstance(manifest["files"], list) or len(manifest["files"]) > MAX_FILES:
        raise BundleError("invalid file inventory")
    if isinstance(manifest["file_count"], bool) or not isinstance(manifest["file_count"], int) or manifest["file_count"] != len(manifest["files"]):
        raise BundleError("file count mismatch")
    if isinstance(manifest["total_bytes"], bool) or not isinstance(manifest["total_bytes"], int):
        raise BundleError("invalid total byte count")
    extracted = _read_tar_members(artifact, compressed=True, allowed_count=MAX_FILES + 100)
    if len(extracted) != len(manifest["files"]) or len(extracted) != manifest["file_count"]:
        raise BundleError("file inventory count mismatch")
    inventory: dict[str, tuple[int, str]] = {}
    for item in manifest["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            raise BundleError("invalid inventory entry")
        path = _safe_name(item["path"])
        size, digest = item["size"], item["sha256"]
        if isinstance(size, bool) or not isinstance(size, int) or size < 0 or size > MAX_FILE_BYTES:
            raise BundleError("invalid inventory size")
        if not isinstance(digest, str) or not HEX64.fullmatch(digest) or path in inventory:
            raise BundleError("invalid inventory digest or duplicate path")
        inventory[path] = (size, digest)
    total = 0
    for path, content in extracted.items():
        size, digest = inventory.get(path, (-1, ""))
        actual = hashlib.sha256(content).hexdigest()
        if size != len(content) or digest != actual:
            raise BundleError("file inventory mismatch")
        total += size
    if total != manifest["total_bytes"] or total > MAX_TOTAL_BYTES:
        raise BundleError("total byte count mismatch")
    return VerifiedBundle(manifest=manifest, files=tuple(
        VerifiedFile(path, len(content), hashlib.sha256(content).hexdigest())
        for path, content in sorted(extracted.items())
    ))
