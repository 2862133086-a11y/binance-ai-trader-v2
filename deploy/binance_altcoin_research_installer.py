#!/usr/bin/env python3
"""Root-only atomic installer for signed altcoin research releases."""
from __future__ import annotations

import ctypes
import fcntl
import gzip
import hashlib
import io
import json
import math
import os
import re
from pathlib import Path, PurePosixPath
import pwd
import grp
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

INCOMING = Path("/var/lib/binance-altcoin-deploy/incoming")
STATE_DIR = Path("/var/lib/binance-altcoin-deploy/state")
LAST_RUN = STATE_DIR / "last-run-id"
PUBLIC_KEY = Path("/etc/binance-altcoin-deploy/release-ed25519.pub")
TARGET = Path("/opt/binance-altcoin-research")
BACKEND = TARGET / "backend"
LOCK = Path("/run/lock/binance-altcoin-research-install.lock")
SERVICE = "binance-altcoin-research.service"
SCHEMA = "altcoin-research-release-v1"
MAX_MANIFEST = 64 * 1024
MAX_SIGNATURE = 256
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_FILE = 512 * 1024
MAX_TOTAL = 4 * 1024 * 1024
MAX_TAR_BYTES = 5 * 1024 * 1024
EXPECTED = {
    "backend/strategy/altcoin_monitor.py",
    "backend/strategy/altcoin_public_snapshot.py",
    "backend/strategy/altcoin_scanner.py",
    "backend/strategy/altcoin_liquidity_impact.py",
    "backend/strategy/altcoin_anomaly.py",
    "backend/strategy/altcoin_anomaly_score_v2.py",
    "backend/market_data/order_book_history.py",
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


class DeploymentFailure(RuntimeError):
    pass


def fail(message: str) -> None:
    raise DeploymentFailure(message)


def regular_file(path: Path, maximum: int) -> bytes:
    info = os.lstat(path)
    deploy = pwd.getpwnam("altcoin-deploy")
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or (info.st_uid, info.st_gid) != (deploy.pw_uid, deploy.pw_gid)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size > maximum
    ):
        fail("unsafe bundle file metadata")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
        after = os.fstat(fd)
        if len(data) != info.st_size or (after.st_dev, after.st_ino, after.st_uid, after.st_gid, after.st_nlink, stat.S_IMODE(after.st_mode)) != (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_nlink, 0o600):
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
    if len(signature) != 64:
        fail("Ed25519 signature length is invalid")
    archive_bytes = regular_file(INCOMING / "research.tar.gz", MAX_ARCHIVE)
    key_info = os.lstat(PUBLIC_KEY)
    if not stat.S_ISREG(key_info.st_mode) or (key_info.st_uid, key_info.st_gid) != (0, 0) or key_info.st_nlink != 1 or stat.S_IMODE(key_info.st_mode) != 0o644:
        fail("release verification key is missing or unsafe")
    with tempfile.TemporaryDirectory(prefix="verify-", dir=STATE_DIR) as verify_dir:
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
    commit = manifest.get("commit", "")
    run_id = manifest.get("workflow_run_id")
    if not isinstance(commit, str) or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        fail("manifest commit is invalid")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        fail("manifest workflow run id is invalid")
    if hashlib.sha256(archive_bytes).hexdigest() != manifest.get("archive_sha256"):
        fail("archive digest mismatch")
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != len(EXPECTED) or manifest.get("file_count") != len(EXPECTED):
        fail("manifest file count mismatch")
    declared = {item.get("path"): item for item in entries if isinstance(item, dict)}
    if len(declared) != len(entries) or set(declared) != EXPECTED:
        fail("manifest path allowlist mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes), mode="rb") as compressed:
        decompressed = compressed.read(MAX_TAR_BYTES + 1)
    if len(decompressed) > MAX_TAR_BYTES:
        fail("decompressed release archive exceeds limit")
    extracted: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:") as archive:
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


def exchange_directories(first: Path, second: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "renameat2", None)
    if function is None:
        fail("atomic directory exchange is unavailable")
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    result = function(-100, os.fsencode(first), -100, os.fsencode(second), 2)
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def valid_snapshot(snapshot: Path, activated_at: float) -> bool:
    # The research service account can write this directory. Open with O_NOFOLLOW
    # and validate/read the same file descriptor to avoid a symlink-swap race.
    fd = os.open(snapshot, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024 * 1024:
            return False
        if info.st_mtime < activated_at or time.time() - info.st_mtime > 1800:
            return False
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        if sum(map(len, chunks)) != info.st_size:
            return False
        data = json.loads(b"".join(chunks).decode("utf-8"))
    finally:
        os.close(fd)
    if not isinstance(data, dict) or data.get("schema_version") != 2:
        return False
    if data.get("research_only") is not True or data.get("trading_enabled") is not False:
        return False
    if data.get("status") not in {"success", "partial"} or isinstance(data.get("scanned"), bool) or not isinstance(data.get("scanned"), int) or data.get("scanned") <= 0:
        return False
    results = data.get("results")
    if not isinstance(results, list) or not 1 <= len(results) <= 20:
        return False
    if len(results) != data["scanned"]:
        return False
    seen_symbols = set()
    previous = None
    for item in results:
        if (not isinstance(item, dict)
                or not isinstance(item.get("symbol"), str)
                or not item["symbol"].endswith("USDT")
                or not item["symbol"][:-4].isalnum()
                or item.get("underlying_type") != "COIN"
                or item["symbol"] in seen_symbols):
            return False
        seen_symbols.add(item["symbol"])
        score = item.get("anomaly_score")
        if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score)):
            return False
        key = (score is None, -score if score is not None else 0, item["symbol"])
        if previous is not None and key < previous:
            return False
        previous = key
    return True


def interrupt(_signum, _frame):
    raise InterruptedError("deployment interrupted")


def restart_service() -> None:
    # Clear only this unit's stale start-rate-limit state before a controlled restart.
    subprocess.run(["/usr/bin/systemctl", "reset-failed", SERVICE], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    subprocess.run(["/usr/bin/systemctl", "restart", SERVICE], check=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)


def main() -> int:
    if os.geteuid() != 0 or len(sys.argv) != 1:
        fail("installer must run as root without arguments")
    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    if TARGET.is_symlink() or not TARGET.is_dir() or BACKEND.is_symlink() or not BACKEND.is_dir():
        fail("application or backend target must already exist as real directories")
    target_info = os.lstat(TARGET)
    backend_info = os.lstat(BACKEND)
    if target_info.st_uid != 0 or target_info.st_mode & 0o022 or backend_info.st_uid != 0 or backend_info.st_mode & 0o022:
        fail("application target ownership or permissions are unsafe")
    if STATE_DIR.is_symlink() or not STATE_DIR.is_dir() or (os.lstat(STATE_DIR).st_uid, os.lstat(STATE_DIR).st_gid) != (0, 0) or stat.S_IMODE(os.lstat(STATE_DIR).st_mode) != 0o700:
        fail("deployment state directory is unsafe")
    state_info = os.lstat(LAST_RUN)
    if not stat.S_ISREG(state_info.st_mode) or (state_info.st_uid, state_info.st_gid) != (0, 0) or state_info.st_nlink != 1 or stat.S_IMODE(state_info.st_mode) != 0o600:
        fail("deployment replay state is unsafe")
    os.umask(0o077)
    lock_fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    lock_info = os.fstat(lock_fd)
    if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != 0 or lock_info.st_nlink != 1 or stat.S_IMODE(lock_info.st_mode) != 0o600:
        os.close(lock_fd)
        fail("deployment lock file is unsafe")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        fail("another altcoin research deployment is already running")
    # Read replay state only after acquiring the lock. Otherwise two concurrent
    # deployments can both validate against the same stale run ID.
    try:
        previous_run = int(LAST_RUN.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        os.close(lock_fd)
        fail("deployment replay state is invalid")
    swapped = False
    stopped = False
    service_was_active = False
    stage_context = None
    stage_backend = None
    try:
        manifest, files = verify_bundle()
        if manifest["workflow_run_id"] <= previous_run:
            fail("release replay or rollback rejected")
        service_group = grp.getgrnam("binance-altcoin-research")
        subprocess.run(["/usr/sbin/runuser", "-u", "binance-altcoin-research", "--", "test", "-x", str(TARGET)],
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["/usr/sbin/runuser", "-u", "binance-altcoin-research", "--", "test", "-x", str(BACKEND)],
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        service_was_active = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE]).returncode == 0
        if not service_was_active:
            service_result = subprocess.run(
                ["/usr/bin/systemctl", "show", "-p", "Result", "--value", SERVICE],
                check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=10,
            )
            if service_result.stdout.strip() != "start-limit-hit":
                fail("research service must be active or blocked only by start-limit-hit before deployment")
        stage_context = tempfile.TemporaryDirectory(prefix=".altcoin-stage-", dir=TARGET)
        stage_backend = Path(stage_context.name) / "backend"
        stage_backend.mkdir(mode=0o750)
        os.chown(stage_backend, 0, service_group.gr_gid)
        os.chmod(stage_backend, 0o750)
        for relative, data in files.items():
            relative_path = Path(relative).relative_to("backend")
            destination = stage_backend / relative_path
            parent = stage_backend
            for component in relative_path.parts[:-1]:
                parent = parent / component
                if not parent.exists():
                    parent.mkdir(mode=0o750)
                    os.chown(parent, 0, service_group.gr_gid)
                    os.chmod(parent, 0o750)
            compile(data.decode("utf-8"), relative, "exec")
            fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            os.chown(destination, 0, service_group.gr_gid)
            os.chmod(destination, 0o644)
        if service_was_active:
            subprocess.run(["/usr/bin/systemctl", "stop", SERVICE], check=True,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            stopped = True
        exchange_directories(BACKEND, stage_backend)
        swapped = True
        activated_at = time.time()
        restart_service()
        stopped = False
        subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE], check=True, timeout=10)
        snapshot = Path("/var/www/paperharbor/research/altcoin-research.json")
        deadline = time.monotonic() + 1500
        while time.monotonic() < deadline:
            service_state = subprocess.run(
                ["/usr/bin/systemctl", "is-active", "--quiet", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=10, check=False,
            )
            if service_state.returncode != 0:
                fail("research service became inactive before publishing a valid COIN snapshot")
            try:
                if valid_snapshot(snapshot, activated_at):
                    break
            except (OSError, ValueError, TypeError):
                pass
            time.sleep(3)
        else:
            fail("public research snapshot did not refresh with valid sorted COIN-only paper-only data")
        state_fd, state_tmp_name = tempfile.mkstemp(prefix="last-run-id.", dir=STATE_DIR)
        state_tmp = Path(state_tmp_name)
        try:
            os.fchmod(state_fd, 0o600)
            state_data = (str(manifest["workflow_run_id"]) + "\n").encode("ascii")
            written = os.write(state_fd, state_data)
            if written != len(state_data):
                fail("could not persist deployment replay state")
            os.fsync(state_fd)
        finally:
            os.close(state_fd)
        os.replace(state_tmp, LAST_RUN)
        state_dir_fd = os.open(STATE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(state_dir_fd)
        finally:
            os.close(state_dir_fd)
        swapped = False
        print("ALTCOIN_RESEARCH_DEPLOY_OK")
        return 0
    except Exception:
        needs_restart = service_was_active and (stopped or swapped)
        if swapped and stage_backend is not None:
            if not service_was_active:
                # The service was already unavailable before deployment. Do not
                # bring the old, unfiltered scanner back after a failed attempt.
                try:
                    subprocess.run(["/usr/bin/systemctl", "stop", SERVICE], check=False,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=45)
                except Exception:
                    pass
            exchange_directories(BACKEND, stage_backend)
            swapped = False
        if needs_restart:
            restart_service()
        raise
    finally:
        if stage_context is not None:
            stage_context.cleanup()
        os.close(lock_fd)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DeploymentFailure as error:
        detail = re.sub(r"[^A-Za-z0-9 _.-]", "_", str(error))[:160]
        print(f"ALTCOIN_RESEARCH_DEPLOY_FAILED: {detail}", file=sys.stderr)
        raise SystemExit(1)
    except Exception as error:
        print(
            f"ALTCOIN_RESEARCH_DEPLOY_FAILED: unexpected_{type(error).__name__}",
            file=sys.stderr,
        )
        raise SystemExit(1)
