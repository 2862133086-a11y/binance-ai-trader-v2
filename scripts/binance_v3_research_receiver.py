#!/usr/bin/env python3
"""Forced-command SSH receiver for one exact V3 signed-release operation."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import pwd
import secrets
import stat
import sys
import syslog
import tarfile
import tempfile
import time

INCOMING = Path("/var/lib/binance-v3-deploy/incoming")
STATUS = Path("/var/lib/binance-v3-deploy/status")
REQUEST = INCOMING / "request.json"
LOCK = INCOMING / ".receiver.lock"
OUTER_MAX = 3 * 1024 * 1024
EXPECTED_COMMAND = "deploy-binance-v3-research"
EXPECTED_FILES = {"manifest.json", "manifest.sig", "research.tar.gz"}
LIMITS = {"manifest.json": 64 * 1024, "manifest.sig": 256, "research.tar.gz": 2 * 1024 * 1024}
INSTALL_TIMEOUT_SECONDS = 1560


def audit(result):
    syslog.openlog(ident="binance-v3-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=deploy-binance-v3-research result={result}")


def _validate_directories(account):
    incoming = os.lstat(INCOMING)
    if (not stat.S_ISDIR(incoming.st_mode)
            or (incoming.st_uid, incoming.st_gid, stat.S_IMODE(incoming.st_mode))
            != (account.pw_uid, account.pw_gid, 0o700)):
        raise RuntimeError("incoming directory metadata rejected")
    status = os.lstat(STATUS)
    if (not stat.S_ISDIR(status.st_mode)
            or (status.st_uid, status.st_gid, stat.S_IMODE(status.st_mode))
            != (0, account.pw_gid, 0o750)):
        raise RuntimeError("status directory metadata rejected")


def _read_result(request_id, account):
    path = STATUS / f"{request_id}.json"
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            != (0, account.pw_gid, 0o640)
            or info.st_size > 1024):
        raise RuntimeError("deployment receipt metadata rejected")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_uid, opened.st_gid, opened.st_nlink) != (
                info.st_dev, info.st_ino, 0, account.pw_gid, 1):
            raise RuntimeError("deployment receipt changed while opening")
        payload = os.read(fd, 1025)
        if len(payload) != info.st_size or len(payload) > 1024:
            raise RuntimeError("deployment receipt size mismatch")
    finally:
        os.close(fd)
    result = json.loads(payload.decode("ascii"))
    if result.get("request_id") != request_id or result.get("status") not in {"success", "failed"}:
        raise RuntimeError("deployment receipt content rejected")
    return result


def receive(stream):
    account = pwd.getpwnam("binance-v3-deploy")
    _validate_directories(account)
    lock_fd = os.open(LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
    lock_info = os.fstat(lock_fd)
    if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_nlink != 1
            or (lock_info.st_uid, lock_info.st_gid, stat.S_IMODE(lock_info.st_mode))
            != (account.pw_uid, account.pw_gid, 0o600)):
        os.close(lock_fd)
        raise RuntimeError("receiver lock metadata rejected")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        raise RuntimeError("another V3 deployment request is active")
    outer = None
    marker_temp = None
    created_files = set()
    request_id = secrets.token_hex(16)
    try:
        if os.path.lexists(REQUEST) or any(os.path.lexists(INCOMING / name) for name in EXPECTED_FILES):
            raise RuntimeError("stale or active deployment bundle already exists")
        with tempfile.NamedTemporaryFile(dir=INCOMING, prefix=".transfer-", suffix=".tar", delete=False) as handle:
            outer = Path(handle.name)
            os.fchmod(handle.fileno(), 0o600)
            total = 0
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > OUTER_MAX:
                    raise RuntimeError("transfer exceeds size limit")
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        with tarfile.open(outer, mode="r:") as archive:
            members = archive.getmembers()
            if len(members) != len(EXPECTED_FILES):
                raise RuntimeError("transfer entry count mismatch")
            seen = set()
            for member in members:
                if (member.name not in EXPECTED_FILES or member.name in seen
                        or not member.isfile() or member.issym() or member.islnk()
                        or member.isdev() or member.size < 1 or member.size > LIMITS[member.name]):
                    raise RuntimeError("transfer entry rejected")
                seen.add(member.name)
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError("transfer entry unreadable")
                data = source.read(LIMITS[member.name] + 1)
                if len(data) != member.size or len(data) > LIMITS[member.name]:
                    raise RuntimeError("transfer entry size mismatch")
                destination = INCOMING / member.name
                fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(fd, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
                created_files.add(destination)
            if seen != EXPECTED_FILES:
                raise RuntimeError("transfer file set mismatch")

        marker_temp = INCOMING / f".request-{request_id}.tmp"
        marker_fd = os.open(marker_temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(marker_fd, "wb") as marker:
            marker.write((request_id + "\n").encode("ascii"))
            marker.flush()
            os.fsync(marker.fileno())
        os.replace(marker_temp, REQUEST)
        directory_fd = os.open(INCOMING, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

        deadline = time.monotonic() + INSTALL_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            result = _read_result(request_id, account)
            if result is not None:
                if result["status"] != "success":
                    raise RuntimeError("V3 installer rejected the signed release")
                sys.stdout.write("BINANCE_V3_RESEARCH_DEPLOY_OK\n")
                return 0
            time.sleep(0.5)
        raise RuntimeError("V3 deployment worker timed out")
    finally:
        if outer is not None:
            outer.unlink(missing_ok=True)
        for path in created_files:
            path.unlink(missing_ok=True)
        REQUEST.unlink(missing_ok=True)
        if marker_temp is not None:
            marker_temp.unlink(missing_ok=True)
        os.close(lock_fd)


def main():
    try:
        account = pwd.getpwnam("binance-v3-deploy")
        if os.geteuid() != account.pw_uid or os.environ.get("SSH_ORIGINAL_COMMAND", "") != EXPECTED_COMMAND:
            raise RuntimeError("forced command rejected")
        result = receive(sys.stdin.buffer)
        audit("success")
        return result
    except Exception as error:
        audit(type(error).__name__)
        print("BINANCE_V3_RESEARCH_DEPLOY_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
