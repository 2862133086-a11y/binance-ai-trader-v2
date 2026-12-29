"""Paper API release profile layered on the generic signed bundle verifier.

The signed archive must contain exactly the generated Python import closure plus
one signed closure inventory. No configuration, credentials, database, runtime
state, dependency tree, or unrelated repository file is accepted.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import PurePosixPath

from deploy.backend_release_bundle import (
    MAX_ARTIFACT,
    MAX_FILES,
    BundleError,
    VerifiedBundle,
    _read_tar_members,
    canonical_json,
    verify_bundle,
)
from deploy.backend_release_trust import TrustError

CLOSURE_PATH = "deploy/paper-api-import-closure.json"
CLOSURE_SCHEMA = "paper-api-python-import-closure-v1"
ENTRYPOINT = "backend/api/server.py"
_FORBIDDEN_PARTS = {
    ".git", ".venv", "venv", "__pycache__", "data", "logs", "runtime",
    "backups", "node_modules",
}
_FORBIDDEN_SUFFIXES = {
    ".env", ".sqlite", ".sqlite3", ".db", ".pem", ".key", ".p12", ".pfx",
}


class PaperAPIReleaseError(ValueError):
    """The signed bundle is valid generically but violates the Paper API profile."""


def _validate_source_path(value: object) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8")) > 240:
        raise PaperAPIReleaseError("invalid Paper API source path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or path.as_posix() != value
        or any(part in {"", ".", ".."} for part in path.parts)
        or not value.startswith("backend/")
        or path.suffix != ".py"
        or any(part.casefold() in _FORBIDDEN_PARTS or part.casefold().startswith(".env") for part in path.parts)
        or path.suffix.casefold() in _FORBIDDEN_SUFFIXES
    ):
        raise PaperAPIReleaseError("source path is outside the Paper API allowlist")
    return value


def verify_paper_api_bundle(
    bundle: bytes,
    public_key: bytes,
    *,
    expected_commit: str | None = None,
    expected_run_id: int | None = None,
) -> VerifiedBundle:
    """Verify Ed25519 signature, generic archive safety, and exact import closure."""
    try:
        verified = verify_bundle(bundle, public_key)
        envelope = _read_tar_members(
            bundle, compressed=False, allowed_count=3, allow_directories=False,
            max_file_bytes=MAX_ARTIFACT,
        )
        files = _read_tar_members(
            envelope["backend.tar.gz"], compressed=True,
            allowed_count=MAX_FILES + 100,
        )
    except BundleError as exc:
        raise PaperAPIReleaseError("signed bundle verification failed") from exc

    manifest = verified.manifest
    if expected_commit is not None and manifest["commit"] != expected_commit:
        raise PaperAPIReleaseError("release commit does not match protected workflow checkout")
    if expected_run_id is not None and manifest["workflow_run_id"] != expected_run_id:
        raise PaperAPIReleaseError("release run ID does not match current workflow")

    closure_bytes = files.pop(CLOSURE_PATH, None)
    if closure_bytes is None:
        raise PaperAPIReleaseError("signed Paper API closure inventory is missing")
    try:
        closure = json.loads(closure_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PaperAPIReleaseError("Paper API closure inventory is invalid JSON") from exc
    if (
        not isinstance(closure, dict)
        or set(closure) != {"schema", "entrypoint", "file_count", "total_bytes", "files"}
        or closure["schema"] != CLOSURE_SCHEMA
        or closure["entrypoint"] != ENTRYPOINT
        or not isinstance(closure["files"], list)
        or canonical_json(closure) != closure_bytes
        or len(closure["files"]) > 500
    ):
        raise PaperAPIReleaseError("Paper API closure schema mismatch")

    declared: dict[str, tuple[int, str]] = {}
    previous = ""
    total = 0
    for item in closure["files"]:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            raise PaperAPIReleaseError("invalid Paper API closure entry")
        path = _validate_source_path(item["path"])
        size, digest = item["size"], item["sha256"]
        if (
            path <= previous
            or isinstance(size, bool) or not isinstance(size, int) or size < 0
            or not isinstance(digest, str) or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
            or path in declared
        ):
            raise PaperAPIReleaseError("noncanonical or duplicate Paper API closure entry")
        previous = path
        declared[path] = (size, digest)
        total += size
    if (
        isinstance(closure["file_count"], bool)
        or not isinstance(closure["file_count"], int)
        or closure["file_count"] != len(declared)
        or isinstance(closure["total_bytes"], bool)
        or not isinstance(closure["total_bytes"], int)
        or closure["total_bytes"] != total
        or total > 64 * 1024 * 1024
        or ENTRYPOINT not in declared
        or set(files) != set(declared)
    ):
        raise PaperAPIReleaseError("archive does not exactly match the signed Paper API import closure")

    for path, content in files.items():
        size, digest = declared[path]
        if len(content) != size or hashlib.sha256(content).hexdigest() != digest:
            raise PaperAPIReleaseError("Paper API source differs from signed closure inventory")

    expected_manifest_paths = set(declared) | {CLOSURE_PATH}
    if {item.path for item in verified.files} != expected_manifest_paths:
        raise PaperAPIReleaseError("manifest inventory contains files outside the Paper API profile")
    return verified


def verify_paper_api_with_trusted_keys(
    bundle: bytes,
    keys: dict[str, bytes],
    *,
    expected_commit: str | None = None,
    expected_run_id: int | None = None,
) -> tuple[str, VerifiedBundle]:
    """Require exactly one trusted signing key to validate the Paper API profile."""
    if not keys:
        raise TrustError("no trusted signing keys configured")
    matches = []
    for key_id, public_key in sorted(keys.items()):
        try:
            result = verify_paper_api_bundle(
                bundle, public_key,
                expected_commit=expected_commit,
                expected_run_id=expected_run_id,
            )
        except PaperAPIReleaseError:
            continue
        matches.append((key_id, result))
    if len(matches) != 1:
        raise TrustError("Paper API release did not match exactly one trusted signing key")
    return matches[0]
