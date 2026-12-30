#!/usr/bin/env python3
"""Forced-command receiver for the isolated Paper API backend release channel.

The SSH account can only upload one bounded bundle or read a sanitized receipt.
A root-owned systemd.path unit observes the completed bundle and invokes the
fixed installer; this receiver never invokes sudo or arbitrary commands.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import stat
import sys
import syslog

INCOMING = Path("/var/lib/binance-backend-deploy/incoming")
STATUS_DIR = Path("/var/lib/binance-backend-deploy/status")
PARTIAL_NAME = "bundle.tar.part"
BUNDLE_NAME = "bundle.tar"
STATUS_NAME = "latest.json"
MAX_BUNDLE = 64 * 1024 * 1024
EXPECTED_ACCOUNT = "binance-backend-deploy"
READ_CHUNK = 1024 * 1024


def _audit(result: str) -> None:
    syslog.openlog(ident="binance-backend-deploy", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=forced-command result={result}")


def _open_incoming(incoming: Path | None = None) -> tuple[int, int, int]:
    account = pwd.getpwnam(EXPECTED_ACCOUNT)
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | getattr(os, "O_DIRECTORY", 0)
    directory_fd = os.open(incoming or INCOMING, flags)
    info = os.fstat(directory_fd)
    if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
        account.pw_uid, account.pw_gid, 0o700
    ):
        os.close(directory_fd)
        raise RuntimeError("incoming directory ownership or mode is unsafe")
    return directory_fd, account.pw_uid, account.pw_gid


def receive(stream, incoming: Path | None = None) -> int:
    directory_fd, uid, gid = _open_incoming(incoming)
    partial_fd = -1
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
        os.unlink(PARTIAL_NAME, dir_fd=directory_fd)
        os.fsync(directory_fd)
        print("BACKEND_BUNDLE_RECEIVED", flush=True)
        return 0
    finally:
        if partial_fd >= 0:
            os.close(partial_fd)
        try:
            os.unlink(PARTIAL_NAME, dir_fd=directory_fd)
        except FileNotFoundError:
            pass
        os.close(directory_fd)


def read_status(status_dir: Path | None = None, *, expected_uid: int = 0) -> dict:
    account = pwd.getpwnam(EXPECTED_ACCOUNT)
    directory = status_dir or STATUS_DIR
    dir_fd = os.open(
        directory,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        info = os.fstat(dir_fd)
        if not stat.S_ISDIR(info.st_mode) or (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (
            expected_uid, account.pw_gid, 0o750
        ):
            raise RuntimeError("status directory ownership or mode is unsafe")
        try:
            fd = os.open(STATUS_NAME, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        except FileNotFoundError:
            return {"status": "pending", "code": "NO_RECEIPT"}
        try:
            file_info = os.fstat(fd)
            if (
                not stat.S_ISREG(file_info.st_mode)
                or (file_info.st_uid, file_info.st_gid, stat.S_IMODE(file_info.st_mode)) != (
                    expected_uid, account.pw_gid, 0o640
                )
                or file_info.st_nlink != 1
                or file_info.st_size < 1
                or file_info.st_size > 4096
            ):
                raise RuntimeError("status file ownership or mode is unsafe")
            chunks = []
            total = 0
            while True:
                chunk = os.read(fd, 4097 - total)
                if not chunk:
                    break
                total += len(chunk)
                if total > 4096:
                    raise RuntimeError("status file exceeds size limit")
                chunks.append(chunk)
            raw = b"".join(chunks)
            if len(raw) != file_info.st_size:
                raise RuntimeError("status file changed while reading")
        finally:
            os.close(fd)
        data = json.loads(raw.decode("utf-8"))
        allowed = {"status", "commit", "run_id", "code", "updated_at"}
        if not isinstance(data, dict) or set(data) != allowed:
            raise RuntimeError("status receipt schema is invalid")
        if data["status"] not in {"running", "success", "failed"}:
            raise RuntimeError("status receipt state is invalid")
        if not isinstance(data["commit"], str) or not isinstance(data["run_id"], int):
            raise RuntimeError("status receipt identity is invalid")
        if not isinstance(data["code"], str) or not data["code"].isascii() or not data["code"].replace("_", "").isalnum():
            raise RuntimeError("status receipt code is invalid")
        if not isinstance(data["updated_at"], str) or len(data["updated_at"]) > 32:
            raise RuntimeError("status receipt timestamp is invalid")
        return data
    finally:
        os.close(dir_fd)


def main() -> int:
    try:
        account = pwd.getpwnam(EXPECTED_ACCOUNT)
        if os.geteuid() != account.pw_uid:
            _audit("rejected_identity")
            print("BACKEND_DEPLOY_REJECTED", file=sys.stderr)
            return 1
        command = os.environ.get("SSH_ORIGINAL_COMMAND", "")
        if command == "deploy-backend":
            _audit("receive_started")
            return receive(sys.stdin.buffer)
        if command == "status":
            print(json.dumps(read_status(), sort_keys=True, separators=(",", ":")), flush=True)
            return 0
        _audit("rejected_command")
        print("BACKEND_DEPLOY_REJECTED", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, KeyError, ValueError, json.JSONDecodeError) as exc:
        _audit(type(exc).__name__)
        print("BACKEND_DEPLOY_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
