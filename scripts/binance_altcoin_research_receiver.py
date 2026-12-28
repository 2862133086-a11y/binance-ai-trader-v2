#!/usr/bin/env python3
"""SSH forced-command receiver for the single altcoin research release operation."""
from __future__ import annotations
import os
import re
from pathlib import Path
import pwd
import stat
import subprocess
import sys
import syslog
import tarfile

INCOMING = Path("/var/lib/binance-altcoin-deploy/incoming")
OUTER = INCOMING / "transfer.tar.gz"
INSTALLER = "/usr/local/sbin/binance-altcoin-research-install"
EXPECTED_COMMAND = "deploy-altcoin-research"
MAX_TRANSFER = 3 * 1024 * 1024
EXPECTED_FILES = {"manifest.json", "manifest.sig", "research.tar.gz"}
LIMITS = {"manifest.json": 64 * 1024, "manifest.sig": 256, "research.tar.gz": 2 * 1024 * 1024}

def audit(result: str) -> None:
    syslog.openlog(ident="binance-altcoin-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=deploy-altcoin-research result={result}")

def receive(stream) -> int:
    account = pwd.getpwnam("altcoin-deploy")
    info = os.lstat(INCOMING)
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (account.pw_uid, account.pw_gid, 0o700):
        raise RuntimeError("unsafe incoming directory")
    fd = os.open(OUTER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    total = 0
    try:
        with os.fdopen(fd, "wb") as output:
            while True:
                chunk = stream.read(min(65536, MAX_TRANSFER + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_TRANSFER:
                    raise RuntimeError("transfer exceeds limit")
                output.write(chunk)
            if total == 0:
                raise RuntimeError("empty transfer")
            output.flush()
            os.fsync(output.fileno())
        with tarfile.open(OUTER, "r:") as archive:
            members = archive.getmembers()
            if len(members) != len(EXPECTED_FILES) or {m.name for m in members} != EXPECTED_FILES:
                raise RuntimeError("unexpected transfer entries")
            for member in members:
                if not member.isfile() or member.issym() or member.islnk() or member.isdev() or member.size > LIMITS[member.name]:
                    raise RuntimeError("unsafe transfer member")
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError("unreadable transfer member")
                data = source.read(LIMITS[member.name] + 1)
                if len(data) != member.size or len(data) > LIMITS[member.name]:
                    raise RuntimeError("invalid transfer member size")
                destination = INCOMING / member.name
                fd_out = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                with os.fdopen(fd_out, "wb") as output:
                    output.write(data)
                    output.flush()
                    os.fsync(output.fileno())
        result = subprocess.run(
            ["/usr/bin/sudo", "-n", INSTALLER], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=2400, check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        if result.returncode:
            for line in reversed(result.stderr.decode("utf-8", "replace").splitlines()):
                prefix = "ALTCOIN_RESEARCH_DEPLOY_FAILED: "
                if line.startswith(prefix):
                    detail = line[len(prefix):]
                    if re.fullmatch(r"[A-Za-z0-9 _.-]{1,160}", detail):
                        print(prefix + detail, file=sys.stderr)
                    break
            raise RuntimeError("installer rejected release")
        sys.stdout.write("ALTCOIN_RESEARCH_DEPLOY_OK\n")
        return 0
    finally:
        OUTER.unlink(missing_ok=True)
        for name in EXPECTED_FILES:
            (INCOMING / name).unlink(missing_ok=True)

def main() -> int:
    try:
        account = pwd.getpwnam("altcoin-deploy")
        if os.geteuid() != account.pw_uid or os.environ.get("SSH_ORIGINAL_COMMAND", "") != EXPECTED_COMMAND:
            raise RuntimeError("forced command rejected")
        result = receive(sys.stdin.buffer)
        audit("success")
        return result
    except Exception as error:
        audit(type(error).__name__)
        print("ALTCOIN_RESEARCH_DEPLOY_FAILED", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
