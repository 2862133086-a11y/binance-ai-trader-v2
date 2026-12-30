#!/usr/bin/env python3
"""Root-owned, health-gated Paper API backend activation service.

Triggered only by the dedicated systemd.path unit after the forced SSH receiver
atomically places a signed bundle. It preserves SQLite state and rolls the code
pointer back if the authenticated API contract does not become healthy.
"""
from __future__ import annotations

import base64
import grp
import json
import re
import os
from pathlib import Path
import pwd
import secrets
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from deploy.binance_backend_installer import (
    INCOMING_DIR,
    REPLAY_STATE,
    RELEASE_ROOT,
    TRUST_STORE,
    InstallError,
    prepare_release,
)
from deploy.backend_release_activation import activate_release

ACCOUNT = "binance-backend-deploy"
STATUS_DIR = Path("/var/lib/binance-backend-deploy/status")
STATUS_FILE = STATUS_DIR / "latest.json"
BUNDLE_FILE = INCOMING_DIR / "bundle.tar"
DROPIN_DIR = Path("/etc/systemd/system/binance-paper-api.service.d")
DROPIN_FILE = DROPIN_DIR / "90-backend-release.conf"
DROPIN_MARKER = "# Managed by binance-backend-deploy; do not edit."
PYTHON = Path("/opt/binance-ai-trader-v2/.venv/bin/python")
SERVICE = "binance-paper-api.service"
DATABASES = (
    "paper_orders.sqlite3",
    "strategy_registry.sqlite3",
    "strategy_research_queue.sqlite3",
    "funding_datasets.sqlite3",
    "funding_arbitrage_history.sqlite3",
    "unified_portfolio.sqlite3",
    "alert_audit.sqlite3",
)
DATABASE_ROOT = Path("/var/lib/binance-ai-trader")
BACKUP_ROOT = Path("/var/backups/binance-paper-api")
AUTH_ENV = Path("/etc/binance-ai-trader/auth.env")


class DeploymentError(RuntimeError):
    """Backend activation preflight or service transition failed safely."""


def _write_status(status: str, commit: str, run_id: int, code: str) -> None:
    account = pwd.getpwnam(ACCOUNT)
    if status not in {"running", "success", "failed"} or not code.replace("_", "").isalnum():
        raise DeploymentError("invalid deployment receipt")
    STATUS_DIR.mkdir(mode=0o750, parents=True, exist_ok=True)
    info = os.lstat(STATUS_DIR)
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
        0, account.pw_gid, 0o750
    ):
        raise DeploymentError("status directory ownership or mode is unsafe")
    document = {
        "status": status,
        "commit": commit,
        "run_id": run_id,
        "code": code,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    payload = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    fd, name = tempfile.mkstemp(prefix=".receipt-", dir=STATUS_DIR)
    temp = Path(name)
    try:
        os.fchown(fd, 0, account.pw_gid)
        os.fchmod(fd, 0o640)
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise DeploymentError("short write while updating deployment receipt")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp, STATUS_FILE)
        directory_fd = os.open(STATUS_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        temp.unlink(missing_ok=True)


def _check_auth_environment() -> None:
    info = os.lstat(AUTH_ENV)
    trader_gid = grp.getgrnam("binance-trader").gr_gid
    if not stat.S_ISREG(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (0, trader_gid, 0o640):
        raise DeploymentError("authentication environment ownership or mode is unsafe")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(AUTH_ENV, flags)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_uid, opened.st_gid, stat.S_IMODE(opened.st_mode)) != (info.st_dev, info.st_ino, info.st_uid, info.st_gid, 0o640) or opened.st_nlink != 1:
            raise DeploymentError("authentication environment changed while opening")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 1024 * 1024:
                raise DeploymentError("authentication environment exceeds size limit")
            chunks.append(chunk)
        raw = b"".join(chunks).decode("utf-8")
    finally:
        os.close(fd)
    values = {}
    for line in raw.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            if key in {"AUTH_PASSWORD_HASH", "AUTH_SESSION_SECRET"}:
                if key in values:
                    raise DeploymentError("duplicate authentication setting")
                values[key] = value.strip()
    if not values.get("AUTH_PASSWORD_HASH") or len(values.get("AUTH_SESSION_SECRET", "").encode("utf-8")) < 32:
        raise DeploymentError("authentication environment is incomplete")
    parts = values["AUTH_PASSWORD_HASH"].split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise DeploymentError("authentication password hash format is invalid")
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
    except ValueError:
        raise DeploymentError("authentication password hash parameters are invalid") from None
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", parts[4]) or not re.fullmatch(r"[A-Za-z0-9_-]+", parts[5]):
            raise ValueError
        salt = base64.b64decode(parts[4] + "=" * (-len(parts[4]) % 4), altchars=b"-_", validate=True)
        digest = base64.b64decode(parts[5] + "=" * (-len(parts[5]) % 4), altchars=b"-_", validate=True)
    except (ValueError, TypeError):
        raise DeploymentError("authentication password hash encoding is invalid") from None
    if (n not in {2**14, 2**15} or r != 8 or p != 1 or not 16 <= len(salt) <= 64 or not 32 <= len(digest) <= 64):
        raise DeploymentError("authentication password hash parameters are unsafe")


def _backup_databases(run_id: int) -> Path:
    trader = pwd.getpwnam("binance-trader")
    directory_info = os.lstat(DATABASE_ROOT)
    if not stat.S_ISDIR(directory_info.st_mode) or stat.S_ISLNK(directory_info.st_mode) or (directory_info.st_uid, directory_info.st_gid, stat.S_IMODE(directory_info.st_mode)) != (trader.pw_uid, trader.pw_gid, 0o700):
        raise DeploymentError("Paper database directory identity is unsafe")
    existing = []
    for name in DATABASES:
        source = DATABASE_ROOT / name
        try:
            info = os.lstat(source)
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or (info.st_uid, info.st_gid) != (trader.pw_uid, trader.pw_gid) or stat.S_IMODE(info.st_mode) & 0o007:
            raise DeploymentError("paper database identity is unsafe")
        existing.append((source, info.st_size))
    if not existing:
        raise DeploymentError("no known Paper API SQLite database was found")
    required = sum(size for _, size in existing) + 100 * 1024 * 1024
    if shutil.disk_usage("/var/backups").free < required:
        raise DeploymentError("insufficient free space for verified SQLite backups")
    BACKUP_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    root_info = os.lstat(BACKUP_ROOT)
    if not stat.S_ISDIR(root_info.st_mode) or root_info.st_uid != 0 or stat.S_IMODE(root_info.st_mode) != 0o700:
        raise DeploymentError("database backup root ownership or mode is unsafe")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = BACKUP_ROOT / f"{stamp}-{run_id}-{secrets.token_hex(4)}"
    backup_dir.mkdir(mode=0o700)
    for source, _ in existing:
        destination = backup_dir / source.name
        try:
            source_db = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=10)
            destination_db = sqlite3.connect(destination)
            try:
                check = source_db.execute("PRAGMA quick_check").fetchone()
                if not check or check[0] != "ok":
                    raise DeploymentError("source SQLite integrity check failed")
                source_db.backup(destination_db)
                destination_db.commit()
                copied = destination_db.execute("PRAGMA quick_check").fetchone()
                if not copied or copied[0] != "ok":
                    raise DeploymentError("SQLite backup integrity check failed")
            finally:
                destination_db.close()
                source_db.close()
            os.chmod(destination, 0o600)
        except (sqlite3.Error, OSError) as exc:
            raise DeploymentError("SQLite backup failed") from exc
    return backup_dir


def _dropin_content() -> str:
    return (
        DROPIN_MARKER + "\n"
        "[Service]\n"
        "ExecStart=\n"
        f"ExecStart={PYTHON} -c \"import sys; sys.path.insert(0, '/opt/binance-backend/current'); from backend.api.server import main; raise SystemExit(main())\"\n"
    )


def _set_dropin(release_name: str | None) -> None:
    if release_name is None:
        try:
            current = DROPIN_FILE.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        if not current.startswith(DROPIN_MARKER):
            raise DeploymentError("refusing to remove an unmanaged systemd drop-in")
        DROPIN_FILE.unlink()
        return
    if not PYTHON.is_file() or not os.access(PYTHON, os.X_OK):
        raise DeploymentError("existing Paper API virtualenv is unavailable")
    DROPIN_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory_info = os.lstat(DROPIN_DIR)
    if not stat.S_ISDIR(directory_info.st_mode) or directory_info.st_uid != 0:
        raise DeploymentError("systemd drop-in directory is unsafe")
    if DROPIN_FILE.exists() or DROPIN_FILE.is_symlink():
        existing = DROPIN_FILE.read_text(encoding="utf-8") if DROPIN_FILE.is_file() and not DROPIN_FILE.is_symlink() else ""
        if not existing.startswith(DROPIN_MARKER):
            raise DeploymentError("refusing to overwrite an unmanaged systemd drop-in")
    fd, name = tempfile.mkstemp(prefix=".backend-release-", dir=DROPIN_DIR)
    temp = Path(name)
    try:
        os.fchmod(fd, 0o644)
        payload = _dropin_content().encode("utf-8")
        view = memoryview(payload)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise DeploymentError("short write while creating systemd drop-in")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp, DROPIN_FILE)
        dir_fd = os.open(DROPIN_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        temp.unlink(missing_ok=True)


def _http_json(path: str, expected_status: int):
    try:
        with urlopen("http://127.0.0.1:8000" + path, timeout=2) as response:
            if response.status != expected_status:
                return None
            return json.loads(response.read(64 * 1024).decode("utf-8"))
    except HTTPError as exc:
        if exc.code == expected_status:
            return {"_http_status": exc.code}
        return None
    except (OSError, URLError, ValueError):
        return None


def _restart_and_check(release_name: str | None) -> bool:
    try:
        _set_dropin(release_name)
        subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=True, timeout=30, capture_output=True)
        subprocess.run(["/usr/bin/systemctl", "restart", SERVICE], check=True, timeout=90, capture_output=True)
        active = subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVICE], check=False, timeout=10)
        if active.returncode != 0:
            return False
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            health = _http_json("/healthz", 200)
            if isinstance(health, dict) and health.get("status") == "ok":
                if release_name is None:
                    return True
                session = _http_json("/api/v1/auth/session", 200)
                protected = _http_json("/api/v1/paper/account", 401)
                if isinstance(session, dict) and session.get("authenticated") is False and protected == {"_http_status": 401}:
                    return True
            time.sleep(2)
        return False
    except (OSError, subprocess.SubprocessError, DeploymentError):
        return False


def deploy_pending_bundle() -> int:
    if os.geteuid() != 0:
        raise DeploymentError("deployment runner must execute as root")
    account = pwd.getpwnam(ACCOUNT)
    incoming_info = os.lstat(INCOMING_DIR)
    if not stat.S_ISDIR(incoming_info.st_mode) or (incoming_info.st_uid, incoming_info.st_gid, stat.S_IMODE(incoming_info.st_mode)) != (
        account.pw_uid, account.pw_gid, 0o700
    ):
        raise DeploymentError("incoming directory ownership or mode is unsafe")
    bundle_info = os.lstat(BUNDLE_FILE)
    if not stat.S_ISREG(bundle_info.st_mode) or (bundle_info.st_uid, bundle_info.st_gid, stat.S_IMODE(bundle_info.st_mode)) != (
        account.pw_uid, account.pw_gid, 0o600
    ) or bundle_info.st_nlink != 1:
        raise DeploymentError("incoming bundle identity or mode is unsafe")

    _write_status("running", "pending", 0, "INSTALLING")
    try:
        _check_auth_environment()
        bundle = BUNDLE_FILE.read_bytes()
        release = prepare_release(
            bundle, trust_store=TRUST_STORE, replay_state=REPLAY_STATE, release_root=RELEASE_ROOT,
        )
        commit, run_text = release.name.rsplit("-", 1)
        run_id = int(run_text)
        required = (
            release / "backend" / "api" / "auth.py",
            release / "backend" / "api" / "app.py",
            release / "backend" / "api" / "server.py",
            release / "backend" / "trading" / "paper_runtime.py",
            release / "deploy" / "set_paper_api_password.py",
        )
        for item in required:
            item_info = os.lstat(item)
            if not stat.S_ISREG(item_info.st_mode) or item_info.st_uid != 0:
                raise DeploymentError("required signed backend release file is missing or unsafe")
        _backup_databases(run_id)
        result = activate_release(
            RELEASE_ROOT,
            release.name,
            restart_and_check=_restart_and_check,
        )
        if not result.healthy or result.rolled_back:
            raise DeploymentError("new backend failed health checks; previous release restored")
        _write_status("success", commit, run_id, "BACKEND_RELEASE_ACTIVE")
        return 0
    except Exception as exc:
        _write_status("failed", "unknown", 0, type(exc).__name__.upper()[:48].replace("-", "_"))
        raise
    finally:
        try:
            BUNDLE_FILE.unlink()
            dir_fd = os.open(INCOMING_DIR, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except FileNotFoundError:
            pass


def main() -> int:
    try:
        return deploy_pending_bundle()
    except Exception as exc:
        print(f"BACKEND_DEPLOY_FAILED:{type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
