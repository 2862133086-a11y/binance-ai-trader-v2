#!/usr/bin/env python3
"""Root-only installer for the isolated, signed V3 research release."""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import grp
import re
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import time

INCOMING = Path("/var/lib/binance-v3-deploy/incoming")
STATE_DIR = Path("/var/lib/binance-v3-deploy/state")
LAST_RUN = STATE_DIR / "last-run-id"
PUBLIC_KEY = Path("/etc/binance-v3-research-deploy/release-ed25519.pub")
TARGET = Path("/opt/binance-v3-research")
BACKEND = TARGET / "backend"
LOCK = Path("/run/lock/binance-v3-research-install.lock")
SERVICE = "binance-v3-research.service"
UNIT_TARGET = Path("/etc/systemd/system/binance-v3-research.service")
UNIT_MEMBER = "deploy/systemd/binance-v3-research.service"
SCHEMA = "binance-v3-research-release-v2"
MAX_MANIFEST = 64 * 1024
MAX_SIGNATURE = 256
MAX_ARCHIVE = 2 * 1024 * 1024
MAX_FILE = 512 * 1024
MAX_TOTAL = 4 * 1024 * 1024
MAX_TAR_BYTES = 5 * 1024 * 1024
EXPECTED = set([
    "backend/__init__.py",
    "backend/strategy/__init__.py",
    "backend/market_data/binance_v3_research_runtime.py",
    "backend/market_data/binance_v3_research_pipeline.py",
    "backend/market_data/binance_v3_universe.py",
    "backend/market_data/coingecko_market_cap.py",
    "backend/market_data/binance_v3_collector.py",
    "backend/market_data/binance_depth_websocket.py",
    "backend/market_data/binance_futures.py",
    "backend/market_data/order_book_sync.py",
    "backend/market_data/order_book_history.py",
    "backend/market_data/v3_public_snapshot.py",
    "backend/market_data/v3_public_publisher.py",
    "backend/market_data/data_validator.py",
    "backend/market_data/http_client.py",
    "backend/market_data/kline_provider.py",
    "backend/market_data/kline_integrity_checker.py",
    "backend/market_data/market_data_cache.py",
    "backend/market_data/__init__.py",
    "backend/strategy/altcoin_anomaly_score_v3.py",
    "backend/strategy/altcoin_anomaly_v3_assembler.py",
    "backend/strategy/altcoin_anomaly_v3_btc.py",
    "backend/strategy/altcoin_anomaly_v3_data.py",
    "backend/strategy/altcoin_anomaly_v3_funding.py",
    "backend/strategy/altcoin_anomaly_v3_ma.py",
    "backend/strategy/altcoin_anomaly_v3_mtf.py",
    "backend/strategy/altcoin_anomaly_v3_oi.py",
    "backend/strategy/altcoin_anomaly_v3_orderbook.py",
    "backend/strategy/altcoin_anomaly_v3_price.py",
    "backend/strategy/altcoin_anomaly_v3_quality.py",
    "backend/strategy/altcoin_anomaly_v3_shadow.py",
    "backend/strategy/altcoin_anomaly_v3_volatility.py",
    "deploy/systemd/binance-v3-research.service"
])
SECRET_PARTS = ("secret", "credential", "private", "token", "password", ".env", "key")


class DeploymentFailure(RuntimeError):
    pass


def fail(message):
    raise DeploymentFailure(message)


def run_checked(stage, command, **kwargs):
    """Run one fixed subprocess and expose only a stable, non-sensitive stage label."""
    try:
        return subprocess.run(command, check=True, **kwargs)
    except subprocess.CalledProcessError:
        fail(f"V3 subprocess failed at {stage}")


def safe_read(path, maximum, owner, group, mode):
    info = os.lstat(path)
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (info.st_uid, info.st_gid) != (owner, group)
            or stat.S_IMODE(info.st_mode) != mode or info.st_size > maximum):
        fail("unsafe deployment bundle metadata")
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
        if len(data) != info.st_size or (after.st_dev, after.st_ino, after.st_uid,
                after.st_gid, after.st_nlink, stat.S_IMODE(after.st_mode)) != (
                info.st_dev, info.st_ino, owner, group, 1, mode):
            fail("deployment bundle changed while reading")
        return data
    finally:
        os.close(fd)


def verify_bundle():
    deploy = pwd.getpwnam("binance-v3-deploy")
    info = os.lstat(INCOMING)
    if (not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid,
            stat.S_IMODE(info.st_mode)) != (deploy.pw_uid, deploy.pw_gid, 0o700)):
        fail("V3 incoming directory is unsafe")
    manifest_bytes = safe_read(INCOMING / "manifest.json", MAX_MANIFEST, deploy.pw_uid, deploy.pw_gid, 0o600)
    signature = safe_read(INCOMING / "manifest.sig", MAX_SIGNATURE, deploy.pw_uid, deploy.pw_gid, 0o600)
    archive_bytes = safe_read(INCOMING / "research.tar.gz", MAX_ARCHIVE, deploy.pw_uid, deploy.pw_gid, 0o600)
    if len(signature) != 64:
        fail("Ed25519 signature length is invalid")
    key_info = os.lstat(PUBLIC_KEY)
    if (not stat.S_ISREG(key_info.st_mode) or (key_info.st_uid, key_info.st_gid) != (0, 0)
            or key_info.st_nlink != 1 or stat.S_IMODE(key_info.st_mode) != 0o644):
        fail("V3 release verification key is missing or unsafe")
    with tempfile.TemporaryDirectory(prefix="v3-verify-", dir=STATE_DIR) as temp_dir:
        temp = Path(temp_dir)
        (temp / "manifest.json").write_bytes(manifest_bytes)
        (temp / "manifest.sig").write_bytes(signature)
        run_checked(
            "release_signature_verification",
            ["/usr/bin/openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(PUBLIC_KEY),
             "-rawin", "-in", str(temp / "manifest.json"), "-sigfile", str(temp / "manifest.sig")],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10,
        )
    manifest = json.loads(manifest_bytes)
    canonical = (json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()
    if canonical != manifest_bytes or manifest.get("schema") != SCHEMA:
        fail("V3 manifest is not canonical or schema is unsupported")
    commit = manifest.get("commit", "")
    run_id = manifest.get("workflow_run_id")
    if not isinstance(commit, str) or len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        fail("V3 manifest commit is invalid")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        fail("V3 workflow run id is invalid")
    if hashlib.sha256(archive_bytes).hexdigest() != manifest.get("archive_sha256"):
        fail("V3 archive digest mismatch")
    entries = manifest.get("files")
    if not isinstance(entries, list) or len(entries) != len(EXPECTED) or manifest.get("file_count") != len(EXPECTED):
        fail("V3 manifest file count mismatch")
    declared = {item.get("path"): item for item in entries if isinstance(item, dict)}
    if len(declared) != len(entries) or set(declared) != EXPECTED:
        fail("V3 manifest source allowlist mismatch")
    with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes), mode="rb") as compressed:
        decompressed = compressed.read(MAX_TAR_BYTES + 1)
    if len(decompressed) > MAX_TAR_BYTES:
        fail("V3 decompressed archive exceeds limit")
    extracted = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(decompressed), mode="r:") as archive:
        members = archive.getmembers()
        if len(members) != len(EXPECTED):
            fail("V3 archive entry count mismatch")
        for member in members:
            name = member.name
            pure = PurePosixPath(name)
            if pure.is_absolute() or ".." in pure.parts or str(pure) != name or name not in EXPECTED:
                fail("V3 archive contains unsafe path")
            if name in extracted or not member.isfile() or member.issym() or member.islnk() or member.isdev():
                fail("V3 archive contains duplicate or non-regular entry")
            if any(part.lower().startswith(SECRET_PARTS) for part in pure.parts):
                fail("V3 archive contains secret-like path")
            if member.size <= 0 or member.size > MAX_FILE:
                fail("V3 archive member size is invalid")
            stream = archive.extractfile(member)
            if stream is None:
                fail("V3 archive member cannot be read")
            data = stream.read(MAX_FILE + 1)
            if len(data) != member.size or len(data) > MAX_FILE:
                fail("V3 archive member size mismatch")
            expected = declared[name]
            if expected.get("size") != len(data) or expected.get("sha256") != hashlib.sha256(data).hexdigest():
                fail("V3 manifest member digest mismatch")
            extracted[name] = data
            total += len(data)
    if set(extracted) != EXPECTED or total != manifest.get("total_bytes") or total > MAX_TOTAL:
        fail("V3 release content totals mismatch")
    return manifest, extracted


def exchange_directories(first, second):
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    function = getattr(libc, "renameat2", None)
    if function is None:
        fail("atomic directory exchange is unavailable")
    function.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    function.restype = ctypes.c_int
    if function(-100, os.fsencode(first), -100, os.fsencode(second), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def valid_research_snapshot(path, activated_at):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
            return False
        if info.st_mtime < activated_at or time.time() - info.st_mtime > 900:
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
    if not isinstance(data, dict):
        return False
    if (data.get("runtime") != "v3_independent_research"
            or data.get("research_only") is not True
            or data.get("scoring_allowed") is not False
            or data.get("scoring_invoked") is not False
            or data.get("ranking_enabled") is not False
            or data.get("trading_enabled") is not False):
        return False
    if data.get("status") not in {"success", "partial"}:
        return False
    if data.get("market_cap_filter_status") != "passed":
        return False
    market_cap_filter = data.get("market_cap_filter")
    if not isinstance(market_cap_filter, dict) or market_cap_filter.get("status") != "success":
        return False
    collection = data.get("collection")
    if (not isinstance(collection, dict)
            or collection.get("research_only") is not True
            or collection.get("ranking_enabled") is not False
            or collection.get("trading_enabled") is not False):
        return False
    results = collection.get("results")
    if not isinstance(results, dict) or not 1 <= len(results) <= 20:
        return False
    for symbol, item in results.items():
        if (not isinstance(symbol, str) or not symbol.endswith("USDT")
                or not symbol[:-4].isalnum() or not isinstance(item, dict)
                or item.get("status") not in {"success", "incomplete"}):
            return False
    ready_count = collection.get("ready_count")
    actual_ready = sum(item.get("status") == "success" for item in results.values())
    if (isinstance(ready_count, bool) or not isinstance(ready_count, int)
            or ready_count != actual_ready or ready_count < 1):
        return False
    return True



def validate_unit_template(data):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        fail("V3 systemd unit is not UTF-8")
    required = (
        "User=binance-v3-research",
        "Group=binance-v3-research",
        "--public-snapshot-output /var/lib/binance-v3-publish-input/altcoin-research-v3.json",
        "ReadWritePaths=/var/lib/binance-v3-research /var/lib/binance-v3-publish-input",
        "NoNewPrivileges=true",
        "ProtectSystem=strict",
        "CapabilityBoundingSet=",
        "WantedBy=multi-user.target",
    )
    if (any(item not in text for item in required)
            or "ExecStart=/bin/sh" in text or "ExecStart=/usr/bin/bash" in text):
        fail("signed V3 systemd unit failed its security contract")
    return data


def atomic_install_unit(data):
    fd, temporary = tempfile.mkstemp(prefix=".binance-v3-research.service.",
                                     dir=UNIT_TARGET.parent)
    try:
        os.fchmod(fd, 0o644)
        os.fchown(fd, 0, 0)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, UNIT_TARGET)
        directory_fd = os.open(UNIT_TARGET.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def restart_service():
    run_checked("service_reset_failed", ["/usr/bin/systemctl", "reset-failed", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
    run_checked("service_restart", ["/usr/bin/systemctl", "restart", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)


def _staged_preflight_failure_category(result):
    """Return a bounded diagnostic label; never expose subprocess output."""
    diagnostic = result.stdout + "\n" + result.stderr
    lowered = diagnostic.lower()
    if "modulenotfounderror" in lowered:
        # Expose only a syntactically valid Python module identifier, never the
        # exception text or filesystem path (which may contain sensitive data).
        match = re.search(
            r"""No module named ['"]([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,7})['"]""",
            diagnostic,
        )
        if match and len(match.group(1)) <= 120:
            return "module_not_found:" + match.group(1)
        return "module_not_found:unidentified"
    categories = (
        ("permission_denied", "permissionerror", "permission denied"),
        ("file_not_found", "filenotfounderror", "no such file or directory"),
        ("cli_argument_rejected", "unrecognized arguments"),
        ("systemd_transient_failed", "failed to start transient", "failed to connect to bus",
         "failed to create bus connection", "failed to start transient service unit"),
        ("import_error", "importerror"),
    )
    for category, *markers in categories:
        if any(marker in lowered for marker in markers):
            return category
    if result.returncode == 0:
        return "cli_option_missing"
    return f"runtime_exit_{min(max(int(result.returncode), 0), 255)}"


def validate_staged_runtime(stage_backend, service_user, service_group):
    """Preflight the exact staged entrypoint as the service identity via systemd."""
    stage_import_root = stage_backend.parent
    # Python must enumerate the import root to discover the top-level backend package.
    # Keep it private to the research group while granting that group read/traverse access.
    os.chown(stage_import_root, 0, service_group.gr_gid)
    os.chmod(stage_import_root, 0o750)
    command = [
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        f"--property=User={service_user.pw_name}",
        f"--property=Group={service_group.gr_name}",
        f"--property=WorkingDirectory={stage_import_root}",
        "--property=NoNewPrivileges=true",
        "--property=PrivateTmp=true",
        "--property=PrivateDevices=true",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=true",
        "--property=ProtectKernelTunables=true",
        "--property=ProtectKernelModules=true",
        "--property=ProtectControlGroups=true",
        "--property=ProtectKernelLogs=true",
        "--property=ProtectHostname=true",
        "--property=RestrictSUIDSGID=true",
        "--property=RestrictRealtime=true",
        "--property=LockPersonality=true",
        "--property=CapabilityBoundingSet=",
        "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
        f"--setenv=PATH=/usr/bin:/bin",
        f"--setenv=PYTHONPATH={stage_import_root}",
        "--setenv=PYTHONDONTWRITEBYTECODE=1",
        "--setenv=PYTHONUNBUFFERED=1",
        "--",
        str(TARGET / "venv" / "bin" / "python"),
        "-m", "backend.market_data.binance_v3_research_runtime",
        "--interval-seconds", "300",
        "--limit", "20",
        "--min-quote-volume", "5000000",
        "--output", "/var/lib/binance-v3-research/latest.json",
        "--public-snapshot-output",
        "/var/lib/binance-v3-publish-input/altcoin-research-v3.json",
        "--help",
    ]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=45,
        )
    except (OSError, subprocess.TimeoutExpired):
        fail("V3 staged runtime systemd preflight could not execute")
    if result.returncode != 0 or "--public-snapshot-output" not in result.stdout:
        category = _staged_preflight_failure_category(result)
        fail(f"V3 staged runtime preflight failed: {category}")


def validate_installed_runtime(service_user, service_group):
    """Preflight the exchanged runtime from the real service working directory under systemd sandboxing."""
    command = [
        "/usr/bin/systemd-run", "--wait", "--pipe", "--collect", "--quiet",
        f"--property=User={service_user.pw_name}",
        f"--property=Group={service_group.gr_name}",
        f"--property=WorkingDirectory={TARGET}",
        "--property=NoNewPrivileges=true",
        "--property=PrivateTmp=true",
        "--property=PrivateDevices=true",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=true",
        "--property=ProtectKernelTunables=true",
        "--property=ProtectKernelModules=true",
        "--property=ProtectControlGroups=true",
        "--property=ProtectKernelLogs=true",
        "--property=ProtectHostname=true",
        "--property=RestrictSUIDSGID=true",
        "--property=RestrictRealtime=true",
        "--property=LockPersonality=true",
        "--property=CapabilityBoundingSet=",
        "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
        "--property=ReadWritePaths=/var/lib/binance-v3-research /var/lib/binance-v3-publish-input",
        f"--setenv=PYTHONUNBUFFERED=1",
        f"--setenv=PYTHONDONTWRITEBYTECODE=1",
        "--",
        str(TARGET / "venv" / "bin" / "python"),
        "-m", "backend.market_data.binance_v3_research_runtime",
        "--interval-seconds", "300",
        "--limit", "20",
        "--min-quote-volume", "5000000",
        "--output", "/var/lib/binance-v3-research/latest.json",
        "--public-snapshot-output",
        "/var/lib/binance-v3-publish-input/altcoin-research-v3.json",
        "--help",
    ]
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, timeout=45,
        )
    except (OSError, subprocess.TimeoutExpired):
        fail("V3 installed runtime sandbox preflight could not execute")
    if result.returncode != 0 or "--public-snapshot-output" not in result.stdout:
        fail("V3 installed runtime sandbox preflight failed")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        fail("V3 installer must run as root without arguments")
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(InterruptedError("interrupted")))
    signal.signal(signal.SIGINT, lambda *_: (_ for _ in ()).throw(InterruptedError("interrupted")))
    if TARGET.is_symlink() or not TARGET.is_dir() or BACKEND.is_symlink() or not BACKEND.is_dir():
        fail("V3 application/backend target must already exist as real directories")
    for path in (TARGET, BACKEND):
        info = os.lstat(path)
        if info.st_uid != 0 or info.st_mode & 0o022:
            fail("V3 target ownership or permissions are unsafe")
    state = os.lstat(STATE_DIR)
    if not stat.S_ISDIR(state.st_mode) or (state.st_uid, state.st_gid) != (0, 0) or stat.S_IMODE(state.st_mode) != 0o700:
        fail("V3 deployment state directory is unsafe")
    replay = os.lstat(LAST_RUN)
    if not stat.S_ISREG(replay.st_mode) or (replay.st_uid, replay.st_gid) != (0, 0) or replay.st_nlink != 1 or stat.S_IMODE(replay.st_mode) != 0o600:
        fail("V3 deployment replay state is unsafe")
    os.umask(0o077)
    lock_fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        lock_info = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != 0 or lock_info.st_nlink != 1 or stat.S_IMODE(lock_info.st_mode) != 0o600:
            fail("V3 deployment lock is unsafe")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        os.close(lock_fd)
        raise
    try:
        try:
            previous_run = int(LAST_RUN.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            fail("V3 deployment replay state is invalid")
        manifest, files = verify_bundle()
        if manifest["workflow_run_id"] <= previous_run:
            fail("V3 release replay or rollback rejected")
        service_user = pwd.getpwnam("binance-v3-research")
        service_group = grp.getgrnam("binance-v3-research")
        deploy = pwd.getpwnam("binance-v3-deploy")
        if service_user.pw_gid != service_group.gr_gid or deploy.pw_uid == 0:
            fail("V3 service/deploy account configuration is invalid")
        unit_info = os.lstat(UNIT_TARGET)
        if (not stat.S_ISREG(unit_info.st_mode) or unit_info.st_nlink != 1
                or (unit_info.st_uid, unit_info.st_gid) != (0, 0)
                or stat.S_IMODE(unit_info.st_mode) != 0o644):
            fail("installed V3 systemd unit metadata is unsafe")
        original_unit = UNIT_TARGET.read_bytes()
        if len(original_unit) > 65536:
            fail("installed V3 systemd unit exceeds size limit")
        validate_unit_template(files[UNIT_MEMBER])
        unit_check = subprocess.run(["/usr/bin/systemctl", "cat", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=10)
        if unit_check.returncode != 0:
            fail("V3 dedicated systemd unit is not installed")
        fragment_path = subprocess.run(["/usr/bin/systemctl", "show", "-p", "FragmentPath", "--value", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=10)
        dropin_paths = subprocess.run(["/usr/bin/systemctl", "show", "-p", "DropInPaths", "--value", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, timeout=10)
        if (fragment_path.returncode != 0 or fragment_path.stdout.strip() != str(UNIT_TARGET)
                or dropin_paths.returncode != 0 or dropin_paths.stdout.strip()):
            fail("V3 systemd unit fragment or drop-in layout is unexpected")
        publisher = pwd.getpwnam("binance-v3-publisher")
        if subprocess.run(["/usr/bin/setfacl", "--version"], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode != 0:
            fail("ACL tooling is unavailable for the V3 publisher")
        service_state = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        enabled_state = subprocess.run(["/usr/bin/systemctl", "is-enabled", "--quiet", SERVICE],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        was_active = service_state.returncode == 0
        was_enabled = enabled_state.returncode == 0
        stage_context = tempfile.TemporaryDirectory(prefix=".v3-stage-", dir=TARGET)
        stage_backend = Path(stage_context.name) / "backend"
        stage_backend.mkdir(mode=0o750)
        os.chown(stage_backend, 0, service_group.gr_gid)
        # The installer uses umask 077; restore the intended service-traversable mode.
        os.chmod(stage_backend, 0o750)
        for relative, data in files.items():
            if relative == UNIT_MEMBER:
                continue
            rel = Path(relative).relative_to("backend")
            destination = stage_backend / rel
            parent = stage_backend
            for part in rel.parts[:-1]:
                parent = parent / part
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
        run_checked("staged_publisher_acl", ["/usr/bin/setfacl", "-R", "-m",
                    f"u:{publisher.pw_name}:r-X", str(stage_backend)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, timeout=20)
        validate_staged_runtime(stage_backend, service_user, service_group)
        if was_active:
            run_checked("stop_previously_active_service", ["/usr/bin/systemctl", "stop", SERVICE],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
        backend_exchanged = False
        activated_at = time.time()
        try:
            exchange_directories(BACKEND, stage_backend)
            backend_exchanged = True
            atomic_install_unit(files[UNIT_MEMBER])
            validate_installed_runtime(service_user, service_group)
            run_checked("systemd_daemon_reload", ["/usr/bin/systemctl", "daemon-reload"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            # Repeated approved deployments can exhaust StartLimitBurst even when
            # each prior activation succeeded. Clear only this dedicated unit's
            # rate-limit/failure state immediately before the controlled start.
            run_checked("service_reset_failed_before_activation",
                    ["/usr/bin/systemctl", "reset-failed", SERVICE],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, timeout=10)
            run_checked("enable_and_start_research_service", ["/usr/bin/systemctl", "enable", "--now", SERVICE],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            deadline = time.monotonic() + 1200
            snapshot = Path("/var/lib/binance-v3-research/latest.json")
            while time.monotonic() < deadline:
                if subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10).returncode != 0:
                    fail("V3 research service became inactive during validation")
                try:
                    if valid_research_snapshot(snapshot, activated_at):
                        break
                except (OSError, ValueError, TypeError):
                    pass
                time.sleep(3)
            else:
                fail("V3 service did not produce a fresh verified research-only snapshot")
        except Exception:
            subprocess.run(["/usr/bin/systemctl", "stop", SERVICE], check=False,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            if backend_exchanged:
                exchange_directories(BACKEND, stage_backend)
            atomic_install_unit(original_unit)
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=False,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if not was_enabled:
                subprocess.run(["/usr/bin/systemctl", "disable", SERVICE], check=False,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
            if was_active:
                subprocess.run(["/usr/bin/systemctl", "reset-failed", SERVICE], check=False,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
                subprocess.run(["/usr/bin/systemctl", "start", SERVICE], check=False,
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
            raise
        state_fd, temp_name = tempfile.mkstemp(prefix="last-run-id.", dir=STATE_DIR)
        try:
            os.fchmod(state_fd, 0o600)
            data = (str(manifest["workflow_run_id"]) + "\n").encode("ascii")
            if os.write(state_fd, data) != len(data):
                fail("could not persist V3 deployment replay state")
            os.fsync(state_fd)
        finally:
            os.close(state_fd)
        os.replace(temp_name, LAST_RUN)
        directory_fd = os.open(STATE_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        print("BINANCE_V3_RESEARCH_DEPLOY_OK")
        return 0
    finally:
        os.close(lock_fd)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        safe = type(error).__name__
        if isinstance(error, DeploymentFailure):
            # DeploymentFailure messages are fixed, non-secret validation labels.
            print(f"BINANCE_V3_RESEARCH_DEPLOY_FAILED: {safe}: {str(error)[:160]}", file=sys.stderr)
        else:
            print(f"BINANCE_V3_RESEARCH_DEPLOY_FAILED: {safe}", file=sys.stderr)
        raise SystemExit(1)
