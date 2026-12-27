#!/usr/bin/env python3
"""Forced-command receiver for one bounded backend release bundle.

This process only receives bytes and invokes one fixed root-owned installer.
It does not parse, extract, verify, or activate the release itself.
"""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import syslog

INCOMING = Path("/var/lib/binance-backend-deploy/incoming")
PARTIAL_NAME = "bundle.tar.part"
BUNDLE_NAME = "bundle.tar"
MAX_BUNDLE = 64 * 1024 * 1024
EXPECTED_COMMAND = "deploy-backend"
INSTALLER = "/usr/local/sbin/binance-backend-install"
READ_CHUNK = 1024 * 1024


def _audit(result: str) -> None:
    syslog.openlog(ident="binance-backend-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=deploy-backend result={result}")


def _open_incoming(incoming: Path) -> tuple[int, int, int]:
    account = pwd.getpwnam("vps-deploy")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    flags |= getattr(os, "O_DIRECTORY", 0)
    directory_fd = os.open(incoming, flags)
    info = os.fstat(directory_fd)
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
        account.pw_uid, account.pw_gid, 0o700
    ):
        os.close(directory_fd)
        raise RuntimeError("incoming directory ownership or mode is unsafe")
    return directory_fd, account.pw_uid, account.pw_gid


def receive(stream, incoming: Path | None = None) -> int:
    directory_fd, uid, gid = _open_incoming(incoming or INCOMING)
    partial_fd = -1
    bundle_created = False
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        partial_fd = os.open(PARTIAL_NAME, flags, 0o600, dir_fd=directory_fd)
        opened = os.fstat(partial_fd)
        if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or (opened.st_uid, opened.st_gid) != (uid, gid):
            raise RuntimeError("incoming file identity is unsafe")
        total = 0
        with os.fdopen(partial_fd, "wb", closefd=True) as output:
            partial_fd = -1
            while True:
                chunk = stream.read(min(READ_CHUNK, MAX_BUNDLE + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BUNDLE:
                    raise RuntimeError("bundle exceeds transfer limit")
                output.write(chunk)
            if total == 0:
                raise RuntimeError("empty bundle")
            output.flush()
            os.fsync(output.fileno())

        os.link(
            PARTIAL_NAME, BUNDLE_NAME,
            src_dir_fd=directory_fd, dst_dir_fd=directory_fd,
            follow_symlinks=False,
        )
        bundle_created = True
        os.unlink(PARTIAL_NAME, dir_fd=directory_fd)

        result = subprocess.run(
            ["/usr/bin/sudo", "-n", INSTALLER],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=180,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        if result.returncode != 0:
            raise RuntimeError("signed backend installer rejected the bundle")
        sys.stdout.buffer.write(result.stdout[:4096])
        sys.stdout.buffer.flush()
        return 0
    finally:
        if partial_fd >= 0:
            os.close(partial_fd)
        try:
            os.unlink(PARTIAL_NAME, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        if bundle_created:
            try:
                os.unlink(BUNDLE_NAME, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
        os.close(directory_fd)


def main() -> int:
    try:
        account = pwd.getpwnam("vps-deploy")
        if os.geteuid() != account.pw_uid or os.environ.get("SSH_ORIGINAL_COMMAND", "") != EXPECTED_COMMAND:
            _audit("rejected")
            print("BACKEND_DEPLOY_REJECTED", file=sys.stderr)
            return 1
        result = receive(sys.stdin.buffer)
        _audit("success")
        return result
    except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
        _audit(type(exc).__name__)
        print("BACKEND_DEPLOY_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
