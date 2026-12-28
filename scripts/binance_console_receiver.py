#!/usr/bin/env python3
"""Forced-command receiver for one signed console bundle; no shell or paths."""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import syslog

INCOMING = Path("/var/lib/binance-console/incoming")
BUNDLE = INCOMING / "bundle.tar"
PARTIAL = INCOMING / "bundle.tar.part"
MAX_BUNDLE = 64 * 1024 * 1024
EXPECTED_COMMAND = "deploy-console"
INSTALLER = "/usr/local/sbin/binance-console-install"
CADDY_ROUTE_UPDATER = "/usr/local/sbin/binance-console-caddy-route"


def _audit(result: str) -> None:
    syslog.openlog(ident="binance-console-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=deploy-console result={result}")


def receive(stream, incoming: Path | None = None) -> int:
    incoming = incoming or INCOMING
    account = pwd.getpwnam("vps-deploy")
    info = os.lstat(incoming)
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (account.pw_uid, account.pw_gid, 0o700):
        raise RuntimeError("incoming directory ownership or mode is unsafe")
    fd = os.open(PARTIAL, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    total = 0
    bundle_created = False
    try:
        with os.fdopen(fd, "wb", closefd=True) as output:
            while True:
                chunk = stream.read(min(1024 * 1024, MAX_BUNDLE + 1 - total))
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
        # Hard-link then unlink is atomic and refuses to replace an existing bundle.
        os.link(PARTIAL, BUNDLE, follow_symlinks=False)
        bundle_created = True
        os.unlink(PARTIAL)
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", INSTALLER],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=120,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        if result.returncode != 0:
            raise RuntimeError("signed release installer rejected the bundle")
        sys.stdout.buffer.write(result.stdout[:4096])
        sys.stdout.buffer.flush()
        return 0
    finally:
        PARTIAL.unlink(missing_ok=True)
        if bundle_created:
            BUNDLE.unlink(missing_ok=True)


def main() -> int:
    if os.geteuid() != pwd.getpwnam("vps-deploy").pw_uid:
        _audit("rejected")
        print("CONSOLE_DEPLOY_REJECTED", file=sys.stderr)
        return 1
    original_command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if original_command not in (EXPECTED_COMMAND, "update-console-caddy-route"):
        _audit("rejected")
        print("CONSOLE_DEPLOY_REJECTED", file=sys.stderr)
        return 1
    if original_command == "update-console-caddy-route":
        try:
            result = subprocess.run(
                ["/usr/bin/sudo", "-n", CADDY_ROUTE_UPDATER],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=90,
                check=False,
                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
            )
            if result.returncode != 0:
                raise RuntimeError("console-only Caddy route update failed")
            sys.stdout.buffer.write(result.stdout[:4096])
            sys.stdout.buffer.flush()
            _audit("caddy_route_success")
            return 0
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            _audit(type(exc).__name__)
            print("CONSOLE_CADDY_ROUTE_FAILED", file=sys.stderr)
            return 1
    try:
        result = receive(sys.stdin.buffer)
        _audit("success")
        return result
    except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as exc:
        _audit(type(exc).__name__)
        print("CONSOLE_DEPLOY_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
