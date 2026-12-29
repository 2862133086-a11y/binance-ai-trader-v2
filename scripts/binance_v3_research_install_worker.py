#!/usr/bin/env python3
"""Root-only systemd worker for the isolated V3 signed-release installer."""
from __future__ import annotations

import grp
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import stat
import subprocess
import sys
import tempfile

INCOMING = Path("/var/lib/binance-v3-deploy/incoming")
STATUS = Path("/var/lib/binance-v3-deploy/status")
REQUEST = INCOMING / "request.json"
INSTALLER = "/usr/local/sbin/binance-v3-research-install"
REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")


def _read_request():
    deploy = pwd.getpwnam("binance-v3-deploy")
    info = os.lstat(INCOMING)
    if (not stat.S_ISDIR(info.st_mode)
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            != (deploy.pw_uid, deploy.pw_gid, 0o700)):
        raise RuntimeError("incoming directory metadata rejected")
    fd = os.open(REQUEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                or (before.st_uid, before.st_gid, stat.S_IMODE(before.st_mode))
                != (deploy.pw_uid, deploy.pw_gid, 0o600)
                or before.st_size != 33):
            raise RuntimeError("request marker metadata rejected")
        payload = os.read(fd, 34)
        after = os.fstat(fd)
        if len(payload) != 33 or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise RuntimeError("request marker changed while reading")
    finally:
        os.close(fd)
    request_id = payload.decode("ascii").strip()
    if not REQUEST_ID.fullmatch(request_id):
        raise RuntimeError("request marker format rejected")
    REQUEST.unlink()
    return request_id


def _publish(request_id, status, reason):
    deploy = pwd.getpwnam("binance-v3-deploy")
    info = os.lstat(STATUS)
    if (not stat.S_ISDIR(info.st_mode)
            or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
            != (0, deploy.pw_gid, 0o750)):
        raise RuntimeError("status directory metadata rejected")
    destination = STATUS / f"{request_id}.json"
    payload = (json.dumps({
        "request_id": request_id,
        "status": status,
        "reason": reason,
    }, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")
    fd, temporary = tempfile.mkstemp(prefix=".result-", dir=STATUS)
    try:
        os.fchown(fd, 0, deploy.pw_gid)
        os.fchmod(fd, 0o640)
        if os.write(fd, payload) != len(payload):
            raise OSError("short status write")
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temporary, destination)
        directory_fd = os.open(STATUS, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    # Retain only a small number of completed request receipts.
    receipts = sorted(
        (item for item in STATUS.glob("[0-9a-f]" * 32 + ".json") if item.is_file() and not item.is_symlink()),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )
    for old in receipts[32:]:
        old.unlink(missing_ok=True)


def main():
    if os.geteuid() != 0 or len(sys.argv) != 1:
        raise RuntimeError("V3 install worker must run as root without arguments")
    request_id = _read_request()
    result_status = "failed"
    reason = "installer_failed"
    try:
        result = subprocess.run(
            [INSTALLER],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=1500,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        if result.returncode == 0:
            result_status, reason = "success", "installer_completed"
        else:
            reason = "installer_rejected_release"
            diagnostic = result.stderr.decode("utf-8", errors="replace").splitlines()
            for line in reversed(diagnostic):
                line = line.strip()
                match = re.fullmatch(
                    r"BINANCE_V3_RESEARCH_DEPLOY_FAILED: DeploymentFailure: ([A-Za-z0-9 _./:-]{1,160})",
                    line,
                )
                if match:
                    reason = "installer_rejected: " + match.group(1)
                    print("V3_INSTALLER_DIAGNOSTIC: " + match.group(1), file=sys.stderr)
                    break
                exception_match = re.fullmatch(
                    r"BINANCE_V3_RESEARCH_DEPLOY_FAILED: ([A-Za-z][A-Za-z0-9_]*)",
                    line,
                )
                if exception_match:
                    exception_name = exception_match.group(1)
                    reason = "installer_exception: " + exception_name
                    print("V3_INSTALLER_EXCEPTION: " + exception_name, file=sys.stderr)
                    break
    except subprocess.TimeoutExpired:
        reason = "installer_timeout"
    finally:
        # The installer has finished reading the signed bundle; clear its fixed inputs
        # before publishing completion so a later request cannot collide with stale files.
        for name in ("manifest.json", "manifest.sig", "research.tar.gz"):
            (INCOMING / name).unlink(missing_ok=True)
        directory_fd = os.open(INCOMING, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        _publish(request_id, result_status, reason)
    if result_status != "success":
        print("BINANCE_V3_RESEARCH_DEPLOY_FAILED", file=sys.stderr)
        return 1
    print("BINANCE_V3_RESEARCH_DEPLOY_OK")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as error:
        print(f"BINANCE_V3_RESEARCH_WORKER_FAILED: {type(error).__name__}", file=sys.stderr)
        raise SystemExit(1)
