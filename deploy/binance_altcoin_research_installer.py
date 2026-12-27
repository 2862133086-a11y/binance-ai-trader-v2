#!/usr/bin/env python3
"""Root-only fixed-path installer for signed altcoin research releases."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import grp
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

INCOMING = Path("/var/lib/binance-altcoin-deploy/incoming")
BUNDLE_FILES = ("manifest.json", "manifest.sig", "research.tar.gz")
PUBLIC_KEY = Path("/etc/binance-altcoin-deploy/release-ed25519.pub")
TARGET = Path("/opt/binance-altcoin-research")
LOCK = Path("/run/lock/binance-altcoin-research-install.lock")
SERVICE = "binance-altcoin-research.service"
SCHEMA = "altcoin-research-release-v1"
MAX_MANIFEST = 64 * 1024
MAX_SIGNATURE = 256
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_FILE = 512 * 1024
MAX_TOTAL = 4 * 1024 * 1024
EXPECTED = {
    "backend/strategy/altcoin_monitor.py",
    "backend/strategy/altcoin_public_snapshot.py",
    "backend/strategy/altcoin_scanner.py",
    "backend/strategy/altcoin_anomaly.py",
    "backend/security/redaction.py",
    "backend/security/__init__.py",
    "backend/market_data/binance_futures.py",
    "backend/market_data/kline_provider.py",
    "backend/market_data/kline_integrity_checker.py",
    "backend/market_data/market_data_cache.py",
    "backend/market_data/data_validator.py",
    "backend/market_data/http_client.py",
    "backend/market_data/__init__.py",
}
SECRET_PARTS = ("secret", "credential", "private", "token", "password", ".env", "key")


def fail(message: str) -> None:
    raise RuntimeError(message)


def regular_file(path: Path, maximum: int) -> bytes:
    info = os.lstat(path)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0 or info.st_size > maximum:
        fail("unsafe bundle file metadata")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(path, flags)
    try:
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        if len(data) != info.st_size or (after.st_dev, after.st_ino, after.st_uid, after.st_nlink) != (info.st_dev, info.st_ino, info.st_uid, info.st_nlink):
            fail("bundle file changed while reading")
        return data
    finally:
        os.close(fd)


def verify_bundle() -> tuple[dict, dict[str, bytes]]:
    incoming_info = os.lstat(INCOMING)
    deploy = pwd.getpwnam("altcoin-deploy")
    if not stat.S_ISDIR(incoming_info.st_mode) or (incoming_info.st_uid, incoming_info.st_gid, stat.S_IMODE(incoming_info.st_mode)) != (deploy.pw_uid, deploy.pw_gid, 0o700):
        fail("incoming directory unavailable or unsafe")
    manifest_bytes = regular_file(INCOMING / "manifest.json", MAX_MANIFEST)
    signature = regular_file(INCOMING / "manifest.sig", MAX_SIGNATURE)
    archive_bytes = regular_file(INCOMING / "research.tar.gz", MAX_ARCHIVE)
    if PUBLIC_KEY.is_symlink() or not PUBLIC_KEY.is_file() or os.lstat(PUBLIC_KEY).st_uid != 0:
        fail("release verification key is missing or unsafe")
    with tempfile.TemporaryDirectory(prefix="verify-", dir=LAST_RUN.parent) as verify_dir:
        private = Path(verify_dir)
        (private / "manifest.json").write_bytes(manifest_bytes)
        (private / "manifest.sig").write_bytes(signature)
        subprocess.run(
            ["/usr/bin/openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(PUBLIC_KEY),
             "-rawin", "-in", str(private / "manifest.json"), "-sigfile", str(private / "manifest.sig")],
            check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10,
        )
    manifest = json.loads(manifest_bytes)
    canonical = (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    if canonical != manifest_bytes or manifest.get("schema") != SCHEMA:
        fail("manifest is not canonical or schema is unsupported")
    if hashlib.sha256(archive_bytes).hexdigest() != manifest.get("archive_sha256"):
        fail("archive digest mismatch")
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != len(EXPECTED) or manifest.get("file_count") != len(EXPECTED):
        fail("manifest file count mismatch")
    declared = {item.get("path"): item for item in entries if isinstance(item, dict)}
    if set(declared) != EXPECTED:
        fail("manifest path allowlist mismatch")
    extracted: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as archive:
        members = archive.getmembers()
        if len(members) != len(EXPECTED):
            fail("archive entry count mismatch")
        for member in members:
            name = member.name
            pure = PurePosixPath(name)
            if pure.is_absolute() or ".." in pure.parts or str(pure) != name or name not in EXPECTED:
                fail("archive contains an unsafe path")
            if name in extracted or not member.isfile() or member.issym() or member.islnk() or member.isdev():
                fail("archive contains duplicate or non-regular entry")
            if any(part.lower().startswith(SECRET_PARTS) for part in pure.parts):
                fail("archive contains secret-like path")
            if member.size <= 0 or member.size > MAX_FILE:
                fail("archive member size invalid")
            stream = archive.extractfile(member)
            if stream is None:
                fail("archive member cannot be read")
            data = stream.read(MAX_FILE + 1)
            if len(data) != member.size or len(data) > MAX_FILE:
                fail("archive member size mismatch")
            expected = declared[name]
            if expected.get("size") != len(data) or expected.get("sha256") != hashlib.sha256(data).hexdigest():
                fail("manifest member digest mismatch")
            extracted[name] = data
            total += len(data)
    if set(extracted) != EXPECTED or total != manifest.get("total_bytes") or total > MAX_TOTAL:
        fail("release content totals mismatch")
    return manifest, extracted


def main() -> int:
    if os.geteuid() != 0 or len(sys.argv) != 1:
        fail("installer must run as root without arguments")
    if TARGET.is_symlink() or not TARGET.is_dir():
        fail("application target must already exist as a real directory")
    target_info = os.lstat(TARGET)
    if target_info.st_uid != 0 or target_info.st_mode & 0o022:
        fail("application target ownership or permissions are unsafe")
    os.umask(0o077)
    lock_fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    backup: dict[str, bytes | None] = {}
    changed: list[str] = []
    was_active = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE]).returncode == 0
    try:
        manifest, files = verify_bundle()
        with tempfile.TemporaryDirectory(prefix=".altcoin-release-", dir=TARGET) as stage_name:
            stage = Path(stage_name)
            for relative, data in files.items():
                path = stage / relative
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                path.write_bytes(data)
                path.chmod(0o644)
            subprocess.run(["/usr/bin/python3", "-m", "compileall", "-q", str(stage / "backend")],
                           check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            service_user = pwd.getpwnam("binance-altcoin-research")
            service_group = grp.getgrnam("binance-altcoin-research")
            for relative in sorted(files):
                destination = TARGET / relative
                if destination.is_symlink():
                    fail("target contains symlink")
                if destination.exists():
                    info = os.lstat(destination)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        fail("target file type is unsafe")
                    backup[relative] = destination.read_bytes()
                else:
                    backup[relative] = None
                parent = TARGET
                for component in Path(relative).parts[:-1]:
                    parent = parent / component
                    if parent.exists() or parent.is_symlink():
                        parent_info = os.lstat(parent)
                        if not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode):
                            fail("target parent directory is unsafe")
                    else:
                        parent.mkdir(mode=0o750)
                        os.chown(parent, 0, service_group.gr_gid)
                        os.chmod(parent, 0o750)
                temporary = destination.with_name(destination.name + ".new")
                if temporary.exists() or temporary.is_symlink():
                    fail("stale target temporary file exists")
                shutil.copyfile(stage / relative, temporary, follow_symlinks=False)
                os.chown(temporary, 0, service_group.gr_gid)
                os.chmod(temporary, 0o644)
                os.replace(temporary, destination)
                changed.append(relative)
        subprocess.run(["/usr/bin/systemctl", "restart", SERVICE], check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
        subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE], check=True, timeout=10)
        snapshot = Path("/var/www/paperharbor/research/altcoin-research.json")
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                info = os.stat(snapshot, follow_symlinks=False)
                data = json.loads(snapshot.read_text(encoding="utf-8"))
                if stat.S_ISREG(info.st_mode) and time.time() - info.st_mtime <= 900 and isinstance(data, dict):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(3)
        else:
            fail("public research snapshot did not become fresh and valid")
        print("ALTCOIN_RESEARCH_DEPLOY_OK")
        return 0
    except Exception:
        for relative in reversed(changed):
            destination = TARGET / relative
            old = backup.get(relative)
            if old is None:
                destination.unlink(missing_ok=True)
            else:
                temporary = destination.with_name(destination.name + ".rollback")
                temporary.write_bytes(old)
                temporary.chmod(0o644)
                os.replace(temporary, destination)
        if changed:
            subprocess.run(["/usr/bin/systemctl", "restart", SERVICE], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
        raise
    finally:
        os.close(lock_fd)
        LOCK.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("ALTCOIN_RESEARCH_DEPLOY_FAILED", file=sys.stderr)
        raise SystemExit(1)
