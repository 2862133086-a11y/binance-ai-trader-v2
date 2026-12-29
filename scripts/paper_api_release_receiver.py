#!/usr/bin/env python3
"""Forced-command receiver for Paper API prepare/activate operations only."""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import syslog

INCOMING = Path("/var/lib/binance-paper-api-deploy/incoming")
BUNDLE = INCOMING / "bundle.tar"
PARTIAL = INCOMING / "bundle.tar.part"
MAX_BUNDLE = 64 * 1024 * 1024
PREPARE_COMMAND = "prepare-paper-api"
ACTIVATE_COMMAND = "activate-paper-api"
INSTALLER = "/usr/local/sbin/binance-paper-api-install"
ACTIVATOR = "/usr/local/sbin/binance-paper-api-activate"


def _audit(operation: str, result: str) -> None:
    syslog.openlog(
        ident="paper-api-deploy",
        logoption=syslog.LOG_PID,
        facility=syslog.LOG_AUTHPRIV,
    )
    syslog.syslog(
        syslog.LOG_INFO,
        f"operation={operation} result={result}",
    )


def _check_incoming() -> None:
    account = pwd.getpwnam("paper-api-deploy")
    info = os.lstat(INCOMING)
    if (
        not stat.S_ISDIR(info.st_mode)
        or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
        != (account.pw_uid, account.pw_gid, 0o700)
    ):
        raise RuntimeError("incoming directory identity is unsafe")


def _run_fixed_wrapper(wrapper: str, timeout: int) -> int:
    result = subprocess.run(
        ["/usr/bin/sudo", "-n", wrapper],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
    )
    if result.returncode == 0:
        sys.stdout.buffer.write(result.stdout[:2048])
        sys.stdout.buffer.flush()
    return result.returncode


def receive(stream) -> int:
    _check_incoming()
    fd = os.open(
        PARTIAL,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    bundle_created = False
    total = 0
    try:
        with os.fdopen(fd, "wb", closefd=True) as output:
            while True:
                chunk = stream.read(min(1024 * 1024, MAX_BUNDLE + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BUNDLE:
                    raise RuntimeError("release bundle exceeds transfer limit")
                output.write(chunk)
            if total == 0:
                raise RuntimeError("empty release bundle")
            output.flush()
            os.fsync(output.fileno())
        os.link(PARTIAL, BUNDLE, follow_symlinks=False)
        bundle_created = True
        os.unlink(PARTIAL)
        return _run_fixed_wrapper(INSTALLER, 120)
    finally:
        PARTIAL.unlink(missing_ok=True)
        if bundle_created:
            BUNDLE.unlink(missing_ok=True)


def main() -> int:
    account = pwd.getpwnam("paper-api-deploy")
    if os.geteuid() != account.pw_uid:
        _audit("dispatch", "rejected")
        print("PAPER_API_DEPLOY_REJECTED", file=sys.stderr)
        return 1
    command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        if command == PREPARE_COMMAND:
            result = receive(sys.stdin.buffer)
            _audit("prepare", "success" if result == 0 else "failed")
            print("PAPER_API_RELEASE_PREPARED" if result == 0 else "PAPER_API_PREPARE_FAILED")
            return result
        if command == ACTIVATE_COMMAND:
            if sys.stdin.buffer.read(1):
                raise RuntimeError("activation command does not accept input")
            result = _run_fixed_wrapper(ACTIVATOR, 180)
            _audit("activate", "success" if result == 0 else "failed")
            print("PAPER_API_ACTIVATION_REQUESTED" if result == 0 else "PAPER_API_ACTIVATION_FAILED")
            return result
        _audit("dispatch", "rejected")
        print("PAPER_API_DEPLOY_REJECTED", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired):
        _audit("dispatch", "failed")
        print("PAPER_API_DEPLOY_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
