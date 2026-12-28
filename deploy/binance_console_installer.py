#!/usr/bin/env python3
"""Fail-closed installer for signed Binance console static releases.

This program is intended to be installed root-owned and invoked without arguments
by a narrowly scoped sudo rule. It accepts only one fixed incoming bundle.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time

ROOT = Path("/var/www/binance-console")
RELEASES = ROOT / "releases"
CURRENT = ROOT / "current"
STATE_ROOT = Path("/var/lib/binance-console")
INCOMING = STATE_ROOT / "incoming"
STATE = STATE_ROOT / "state"
BUNDLE = INCOMING / "bundle.tar"
PUBLIC_KEY = Path("/etc/binance-console/release-signing.pub")
SIGNING_DIR = PUBLIC_KEY.parent
MAX_BUNDLE = 64 * 1024 * 1024
MAX_ARTIFACT = 256 * 1024 * 1024
MAX_FILES = 10_000
MAX_PATH = 240
REQUIRED_BUNDLE = {"manifest.json", "manifest.sig", "dist.tar.gz"}
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class InstallError(RuntimeError):
    pass


def _check_real_directory(path: Path, uid: int, gid: int, mode: int) -> None:
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode):
        raise InstallError(f"unsafe directory: {path}")
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (uid, gid, mode):
        raise InstallError(f"unexpected directory ownership or mode: {path}")


def _read_regular_nofollow(path: Path, owner_uid: int, owner_gid: int, max_bytes: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != owner_uid or info.st_gid != owner_gid or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
            raise InstallError("incoming object ownership, mode, or type is unsafe")
        if info.st_size < 1 or info.st_size > max_bytes:
            raise InstallError("incoming object size is outside limits")
        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(1024 * 1024, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        data = b"".join(chunks)
        if len(data) != info.st_size or len(data) > max_bytes:
            raise InstallError("incoming object changed while being read")
        return data
    finally:
        os.close(fd)


def _safe_member_name(name: str) -> str:
    if not name or len(name) > MAX_PATH or "\\" in name or "\x00" in name:
        raise InstallError("invalid archive path")
    raw = name[:-1] if name.endswith("/") else name
    parts = raw.split("/")
    if raw.startswith("/") or any(part in ("", ".", "..") for part in parts):
        raise InstallError("archive path traversal rejected")
    path = PurePosixPath(raw)
    if path.is_absolute():
        raise InstallError("archive path traversal rejected")
    normalized = path.as_posix()
    if not normalized:
        raise InstallError("empty archive path")
    return normalized


def _verify_signature(manifest: bytes, signature: bytes) -> None:
    try:
        key_info = os.lstat(PUBLIC_KEY)
    except OSError as exc:
        raise InstallError("release signing public key is unavailable") from exc
    if not stat.S_ISREG(key_info.st_mode) or key_info.st_uid != 0 or key_info.st_gid != 0 or stat.S_IMODE(key_info.st_mode) != 0o644:
        raise InstallError("release signing public key ownership or mode is unsafe")
    if len(signature) != 64:
        raise InstallError("release signature has an invalid length")
    with tempfile.TemporaryDirectory(prefix="console-signature-") as temp:
        manifest_path = Path(temp) / "manifest.json"
        signature_path = Path(temp) / "manifest.sig"
        manifest_path.write_bytes(manifest)
        signature_path.write_bytes(signature)
        result = subprocess.run(
            ["/usr/bin/openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(PUBLIC_KEY),
             "-rawin", "-in", str(manifest_path), "-sigfile", str(signature_path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10, check=False, env={"PATH": "/usr/bin:/bin", "LANG": "C"},
        )
        if result.returncode != 0:
            raise InstallError("release manifest signature verification failed")


def _bundle_parts(bundle: bytes) -> tuple[bytes, bytes, bytes]:
    found: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) != len(REQUIRED_BUNDLE):
                raise InstallError("bundle must contain exactly three entries")
            for member in members:
                name = _safe_member_name(member.name)
                if name not in REQUIRED_BUNDLE or name in found:
                    raise InstallError("unexpected or duplicate bundle entry")
                if not member.isfile() or member.issym() or member.islnk() or member.size < 1:
                    raise InstallError("bundle entries must be regular files")
                limit = MAX_ARTIFACT if name == "dist.tar.gz" else 16 * 1024
                if member.size > limit:
                    raise InstallError("bundle entry exceeds size limit")
                stream = archive.extractfile(member)
                if stream is None:
                    raise InstallError("cannot read bundle entry")
                data = stream.read(limit + 1)
                if len(data) != member.size or len(data) > limit:
                    raise InstallError("bundle entry size mismatch")
                found[name] = data
    except (tarfile.TarError, OSError) as exc:
        raise InstallError("invalid release bundle") from exc
    if set(found) != REQUIRED_BUNDLE:
        raise InstallError("release bundle is incomplete")
    return found["manifest.json"], found["manifest.sig"], found["dist.tar.gz"]


def _validate_manifest(manifest_bytes: bytes, artifact: bytes) -> dict:
    try:
        manifest = json.loads(manifest_bytes)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InstallError("manifest is not valid JSON") from exc
    expected = {"commit_sha", "run_id", "build_timestamp", "artifact_sha256", "file_count", "total_bytes"}
    if not isinstance(manifest, dict) or set(manifest) != expected:
        raise InstallError("manifest fields do not match the contract")
    if json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() != manifest_bytes:
        raise InstallError("manifest is not in canonical JSON form")
    if not isinstance(manifest["commit_sha"], str) or not COMMIT_RE.fullmatch(manifest["commit_sha"]):
        raise InstallError("invalid commit SHA in manifest")
    if type(manifest["run_id"]) is not int or manifest["run_id"] <= 0:
        raise InstallError("invalid workflow run ID")
    if not isinstance(manifest["build_timestamp"], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", manifest["build_timestamp"]):
        raise InstallError("invalid UTC build timestamp")
    if not isinstance(manifest["artifact_sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", manifest["artifact_sha256"]):
        raise InstallError("invalid artifact digest")
    if hashlib.sha256(artifact).hexdigest() != manifest["artifact_sha256"]:
        raise InstallError("artifact digest mismatch")
    if type(manifest["file_count"]) is not int or not 1 <= manifest["file_count"] <= MAX_FILES:
        raise InstallError("invalid artifact file count")
    if type(manifest["total_bytes"]) is not int or not 1 <= manifest["total_bytes"] <= MAX_ARTIFACT:
        raise InstallError("invalid artifact uncompressed size")
    return manifest


def _extract_artifact(artifact: bytes, destination: Path, manifest: dict) -> None:
    seen: set[str] = set()
    file_count = 0
    total_bytes = 0
    has_index = False
    try:
        with tarfile.open(fileobj=io.BytesIO(artifact), mode="r:gz") as archive:
            members = archive.getmembers()
            if len(members) > MAX_FILES * 2:
                raise InstallError("too many archive entries")
            for member in members:
                name = _safe_member_name(member.name)
                if name in seen:
                    raise InstallError("duplicate archive path")
                seen.add(name)
                if member.isdir():
                    (destination / name).mkdir(parents=True, exist_ok=True, mode=0o750)
                    continue
                if not member.isfile() or member.issym() or member.islnk() or member.isdev() or member.isfifo():
                    raise InstallError("links and special archive entries are forbidden")
                if member.mode & 0o022 or member.size < 0 or member.size > MAX_ARTIFACT:
                    raise InstallError("unsafe file mode or size")
                lower = name.lower()
                if lower.endswith((".map", ".pem", ".key")) or any(part.startswith(".env") for part in PurePosixPath(name).parts):
                    raise InstallError("source maps and secret-like files are forbidden")
                file_count += 1
                total_bytes += member.size
                if file_count > MAX_FILES or total_bytes > MAX_ARTIFACT:
                    raise InstallError("artifact exceeds file or byte limits")
                target = destination / name
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
                stream = archive.extractfile(member)
                if stream is None:
                    raise InstallError("cannot read artifact file")
                data = stream.read(member.size + 1)
                if len(data) != member.size:
                    raise InstallError("artifact file size mismatch")
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                if name == "index.html":
                    has_index = True
    except (tarfile.TarError, OSError) as exc:
        if isinstance(exc, InstallError):
            raise
        raise InstallError("invalid frontend artifact") from exc
    if not has_index or file_count != manifest["file_count"] or total_bytes != manifest["total_bytes"]:
        raise InstallError("artifact manifest counts do not match extracted files")


def _current_matches(current: Path, releases: Path, target: Path) -> bool:
    resolved = current.resolve(strict=True)
    return resolved.is_relative_to(releases.resolve(strict=True)) and resolved == target.resolve(strict=True)


def _restore_current(root: Path, current: Path, old_target: str | None) -> None:
    if old_target is None:
        current.unlink(missing_ok=True)
        return
    rollback_link = root / f".rollback-{os.getpid()}-{time.time_ns()}"
    try:
        os.symlink(old_target, rollback_link)
        os.replace(rollback_link, current)
    finally:
        rollback_link.unlink(missing_ok=True)


def _cleanup_failed_release(releases: Path, current: Path, target: Path) -> None:
    """Remove a failed release only when it is certainly not serving traffic."""
    if not current.exists() and not current.is_symlink():
        is_current = False
    else:
        try:
            is_current = _current_matches(current, releases, target)
        except (OSError, RuntimeError):
            # If the current pointer cannot be resolved after a failed rollback,
            # retain the release rather than risk leaving a dangling live symlink.
            is_current = True
    if not is_current:
        shutil.rmtree(target, ignore_errors=True)


def _activate_release(root: Path, releases: Path, current: Path, target: Path, release_id: str, old_target: str | None) -> None:
    temp_link = root / f".current-{os.getpid()}-{time.time_ns()}"
    try:
        os.symlink(f"releases/{release_id}", temp_link)
        os.replace(temp_link, current)
        if not _current_matches(current, releases, target):
            raise InstallError("active release pointer verification failed")
    except Exception:
        _restore_current(root, current, old_target)
        raise
    finally:
        temp_link.unlink(missing_ok=True)


def install() -> str:
    if os.geteuid() != 0:
        raise InstallError("installer must run as root")
    deploy_account = pwd.getpwnam("vps-deploy")
    deploy_uid = deploy_account.pw_uid
    deploy_gid = deploy_account.pw_gid
    caddy_gid = __import__("grp").getgrnam("caddy").gr_gid
    _check_real_directory(Path("/var/www"), 0, 0, 0o755)
    _check_real_directory(Path("/var/lib"), 0, 0, 0o755)
    _check_real_directory(Path("/etc"), 0, 0, 0o755)
    _check_real_directory(Path("/usr/local/libexec"), 0, 0, 0o755)
    _check_real_directory(SIGNING_DIR, 0, 0, 0o755)
    _check_real_directory(ROOT, 0, caddy_gid, 0o750)
    _check_real_directory(RELEASES, 0, caddy_gid, 0o750)
    _check_real_directory(STATE_ROOT, 0, 0, 0o711)
    _check_real_directory(INCOMING, deploy_uid, deploy_gid, 0o700)
    _check_real_directory(STATE, 0, 0, 0o700)
    if PUBLIC_KEY.is_symlink() or not PUBLIC_KEY.is_file():
        raise InstallError("trusted signing key path is unsafe")
    bundle = _read_regular_nofollow(BUNDLE, deploy_uid, deploy_gid, MAX_BUNDLE)
    manifest_bytes, signature, artifact = _bundle_parts(bundle)
    _verify_signature(manifest_bytes, signature)
    manifest = _validate_manifest(manifest_bytes, artifact)
    release_id = f'{manifest["commit_sha"]}-{manifest["run_id"]}'
    target = RELEASES / release_id
    if target.exists() or target.is_symlink():
        raise InstallError("release ID already exists")
    if shutil.disk_usage(RELEASES).free < (len(artifact) * 3 + 64 * 1024 * 1024):
        raise InstallError("insufficient disk headroom")
    lock_path = STATE / "install.lock"
    lock_fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    os.write(lock_fd, f"pid={os.getpid()} time={int(time.time())}\n".encode())
    os.fsync(lock_fd)
    temp_release = None
    old_target = None
    release_created = False
    try:
        if CURRENT.is_symlink():
            old_target = os.readlink(CURRENT)
            resolved = (ROOT / old_target).resolve(strict=True)
            if not resolved.is_relative_to(RELEASES.resolve(strict=True)):
                raise InstallError("current pointer escapes release directory")
        elif CURRENT.exists():
            raise InstallError("current pointer exists but is not a symlink")
        temp_release = Path(tempfile.mkdtemp(prefix=".staging-", dir=RELEASES))
        _extract_artifact(artifact, temp_release, manifest)
        for directory, dirs, files in os.walk(temp_release):
            os.chown(directory, 0, caddy_gid)
            os.chmod(directory, 0o750)
            for filename in files:
                path = Path(directory) / filename
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    raise InstallError("non-regular file appeared during extraction")
                os.chown(path, 0, caddy_gid)
                os.chmod(path, 0o640)
        os.rename(temp_release, target)
        temp_release = None
        release_created = True
        _activate_release(ROOT, RELEASES, CURRENT, target, release_id, old_target)
        return release_id
    except Exception:
        if release_created:
            _cleanup_failed_release(RELEASES, CURRENT, target)
        raise
    finally:
        if temp_release is not None:
            shutil.rmtree(temp_release, ignore_errors=True)
        os.close(lock_fd)
        os.unlink(lock_path)


if __name__ == "__main__":
    try:
        print(f"BINANCE_CONSOLE_INSTALL_SUCCESS release={install()}")
    except (InstallError, OSError, KeyError, subprocess.TimeoutExpired) as exc:
        print(f"BINANCE_CONSOLE_INSTALL_FAILED reason={type(exc).__name__}", flush=True)
        raise SystemExit(1)
