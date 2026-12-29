#!/usr/bin/env python3
"""Forced-command SSH receiver for one exact V3 signed-release operation."""
from __future__ import annotations

import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import syslog
import tarfile
import tempfile

INCOMING = Path("/var/lib/binance-v3-deploy/incoming")
OUTER_MAX = 3 * 1024 * 1024
EXPECTED_COMMAND = "deploy-binance-v3-research"
INSTALLER = "/usr/local/sbin/binance-v3-research-install"
EXPECTED_FILES = {"manifest.json", "manifest.sig", "research.tar.gz"}
LIMITS = {"manifest.json": 64 * 1024, "manifest.sig": 256, "research.tar.gz": 2 * 1024 * 1024}


def audit(result):
    syslog.openlog(ident="binance-v3-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=deploy-binance-v3-research result={result}")


def receive(stream):
    account = pwd.getpwnam("binance-v3-deploy")
    info = os.lstat(INCOMING)
    if (not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid,
            stat.S_IMODE(info.st_mode)) != (account.pw_uid, account.pw_gid, 0o700)):
        raise RuntimeError("incoming directory metadata rejected")
    outer = None
    try:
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
            if seen != EXPECTED_FILES:
                raise RuntimeError("transfer file set mismatch")
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", INSTALLER],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=1500, check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        if result.returncode:
            raise RuntimeError("V3 installer rejected the release")
        sys.stdout.write("BINANCE_V3_RESEARCH_DEPLOY_OK\n")
        return 0
    finally:
        if outer is not None:
            outer.unlink(missing_ok=True)
        for name in EXPECTED_FILES:
            (INCOMING / name).unlink(missing_ok=True)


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
