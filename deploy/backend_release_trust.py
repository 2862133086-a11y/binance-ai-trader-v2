"""Root-owned Ed25519 trust store and atomic release replay protection.

The installer must call verify_and_claim() before extracting or activating any
release. Key rotation is additive: publish a new key alongside the old key,
then remove the old key in a later trusted-store update.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from deploy.backend_release_bundle import BundleError, VerifiedBundle, canonical_json, verify_bundle

KEY_ID = re.compile(r"^[a-f0-9]{16}$")
HEX_PUBLIC_KEY = re.compile(r"^[a-f0-9]{64}$")
MAX_TRUST_BYTES = 64 * 1024
MAX_REPLAY_BYTES = 8 * 1024 * 1024
MAX_REPLAY_ENTRIES = 100_000
TRUST_SCHEMA = "binance-backend-trust-v1"
REPLAY_SCHEMA = "binance-backend-replay-v1"


class TrustError(ValueError):
    """Trusted-key policy or release replay validation failed."""


def _read_root_file(path: Path, *, expected_uid: int, mode: int, max_bytes: int) -> bytes:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != expected_uid
            or stat.S_IMODE(info.st_mode) != mode
            or info.st_nlink != 1
            or info.st_size < 1
            or info.st_size > max_bytes
        ):
            raise TrustError("trusted state file ownership, mode, or size is unsafe")
        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) != info.st_size or len(data) > max_bytes:
            raise TrustError("trusted state file changed while being read")
        return data
    finally:
        os.close(fd)


def load_trusted_keys(path: Path, *, expected_uid: int = 0) -> dict[str, bytes]:
    """Load root-owned mode-0600 JSON keyring; key IDs are SHA-256 prefixes."""
    try:
        raw = _read_root_file(Path(path), expected_uid=expected_uid, mode=0o600, max_bytes=MAX_TRUST_BYTES)
        document = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TrustError("trusted keyring cannot be read") from exc
    if not isinstance(document, dict) or set(document) != {"schema", "keys"}:
        raise TrustError("trusted keyring schema mismatch")
    if document["schema"] != TRUST_SCHEMA or canonical_json(document) != raw:
        raise TrustError("trusted keyring is not canonical or has an unknown schema")
    entries = document["keys"]
    if not isinstance(entries, dict) or not entries or len(entries) > 32:
        raise TrustError("trusted keyring must contain 1 to 32 keys")
    result: dict[str, bytes] = {}
    fingerprints: set[bytes] = set()
    for key_id, encoded in entries.items():
        if not isinstance(key_id, str) or not KEY_ID.fullmatch(key_id):
            raise TrustError("invalid trusted key ID")
        if not isinstance(encoded, str) or not HEX_PUBLIC_KEY.fullmatch(encoded):
            raise TrustError("invalid Ed25519 public key encoding")
        public_key = bytes.fromhex(encoded)
        expected_id = hashlib.sha256(public_key).hexdigest()[:16]
        if key_id != expected_id or public_key in fingerprints:
            raise TrustError("trusted key ID mismatch or duplicate key")
        result[key_id] = public_key
        fingerprints.add(public_key)
    return result


def verify_with_trusted_keys(bundle: bytes, keys: dict[str, bytes]) -> tuple[str, VerifiedBundle]:
    """Verify a bundle against exactly one trusted key and return its key ID."""
    if not keys:
        raise TrustError("no trusted signing keys configured")
    verified: list[tuple[str, VerifiedBundle]] = []
    for key_id, public_key in sorted(keys.items()):
        try:
            verified.append((key_id, verify_bundle(bundle, public_key)))
        except BundleError:
            continue
    if len(verified) != 1:
        raise TrustError("release signature did not match exactly one trusted key")
    return verified[0]


def _open_state_directory(path: Path, *, expected_uid: int) -> int:
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | getattr(os, "O_DIRECTORY", 0)
    fd = os.open(path, flags)
    info = os.fstat(fd)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) != 0o700:
        os.close(fd)
        raise TrustError("replay state directory must be root-owned mode 0700")
    return fd


def _atomic_write_at(directory_fd: int, name: str, data: bytes, *, expected_uid: int) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".replay-", dir=f"/proc/self/fd/{directory_fd}")
    try:
        os.fchmod(fd, 0o600)
        os.fchown(fd, expected_uid, -1)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.link(
            temporary, name,
            src_dir_fd=None, dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        os.unlink(temporary)
        os.fsync(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _write_replay_at(directory_fd: int, data: bytes, *, expected_uid: int) -> None:
    # Atomic replace is safe while the exclusive directory lock is held.
    fd, temporary = tempfile.mkstemp(prefix=".replay-", dir=f"/proc/self/fd/{directory_fd}")
    try:
        os.fchmod(fd, 0o600)
        os.fchown(fd, expected_uid, -1)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temporary, "accepted.json", dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def claim_release_once(
    state_directory: Path,
    *,
    key_id: str,
    workflow_run_id: int,
    commit: str,
    expected_uid: int = 0,
) -> None:
    """Atomically consume a signed workflow run ID; a run can never be replayed."""
    if not KEY_ID.fullmatch(key_id) or isinstance(workflow_run_id, bool) or not isinstance(workflow_run_id, int) or workflow_run_id <= 0:
        raise TrustError("invalid replay identity")
    if not isinstance(commit, str) or not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise TrustError("invalid replay commit")
    directory_fd = _open_state_directory(Path(state_directory), expected_uid=expected_uid)
    lock_fd = -1
    try:
        lock_flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW
        lock_fd = os.open("accepted.lock", lock_flags, 0o600, dir_fd=directory_fd)
        lock_info = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != expected_uid or stat.S_IMODE(lock_info.st_mode) != 0o600 or lock_info.st_nlink != 1:
            raise TrustError("replay lock file is unsafe")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        try:
            state_fd = os.open("accepted.json", os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW, dir_fd=directory_fd)
        except FileNotFoundError:
            state = {"schema": REPLAY_SCHEMA, "accepted": []}
        else:
            try:
                info = os.fstat(state_fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size > MAX_REPLAY_BYTES:
                    raise TrustError("replay ledger file is unsafe")
                raw_parts = []
                while True:
                    chunk = os.read(state_fd, 65536)
                    if not chunk:
                        break
                    raw_parts.append(chunk)
                raw = b"".join(raw_parts)
                if len(raw) != info.st_size:
                    raise TrustError("replay ledger changed while being read")
                state = json.loads(raw.decode("utf-8"))
                if not isinstance(state, dict) or set(state) != {"schema", "accepted"} or state["schema"] != REPLAY_SCHEMA or canonical_json(state) != raw or not isinstance(state["accepted"], list):
                    raise TrustError("replay ledger schema invalid")
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise TrustError("replay ledger is corrupt") from exc
            finally:
                os.close(state_fd)

        accepted = state["accepted"]
        if len(accepted) >= MAX_REPLAY_ENTRIES:
            raise TrustError("replay ledger capacity reached; refusing new releases")
        if any(
            not isinstance(item, dict)
            or set(item) != {"key_id", "workflow_run_id", "commit"}
            or item["workflow_run_id"] == workflow_run_id
            for item in accepted
        ):
            raise TrustError("release workflow run was already consumed or replay ledger is malformed")
        accepted.append({"key_id": key_id, "workflow_run_id": workflow_run_id, "commit": commit})
        updated = canonical_json(state)
        if len(updated) > MAX_REPLAY_BYTES:
            raise TrustError("replay ledger size limit reached")
        _write_replay_at(directory_fd, updated, expected_uid=expected_uid)
    finally:
        if lock_fd >= 0:
            os.close(lock_fd)
        os.close(directory_fd)


def verify_and_claim(
    bundle: bytes,
    *,
    trust_store: Path,
    replay_state: Path,
    expected_uid: int = 0,
) -> VerifiedBundle:
    """Verify signature/trust and consume its workflow run ID before installation."""
    keys = load_trusted_keys(trust_store, expected_uid=expected_uid)
    key_id, verified = verify_with_trusted_keys(bundle, keys)
    claim_release_once(
        replay_state,
        key_id=key_id,
        workflow_run_id=verified.manifest["workflow_run_id"],
        commit=verified.manifest["commit"],
        expected_uid=expected_uid,
    )
    return verified
