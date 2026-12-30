#!/usr/bin/env python3
"""Interactively set the Paper API owner password without exposing it to argv or logs.

This utility updates only AUTH_PASSWORD_HASH in the existing root-owned auth.env.
It deliberately does not restart systemd or print the password/hash/session secret.
"""
from __future__ import annotations

import getpass
import grp
import hashlib
import os
from pathlib import Path
import secrets
import stat
import time
import re
import sys
import tempfile


AUTH_ENV = Path("/etc/binance-ai-trader/auth.env")
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
MIN_PASSWORD_LENGTH = 14
MAX_PASSWORD_LENGTH = 1024


class PasswordUpdateError(RuntimeError):
    """A password update could not be completed safely."""


def _b64url(data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _hash_password(password: str) -> str:
    if not isinstance(password, str) or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        raise PasswordUpdateError("password length is outside the allowed range")
    if password.strip() != password:
        raise PasswordUpdateError("leading or trailing whitespace is not allowed")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
        p=SCRYPT_P, dklen=SCRYPT_DKLEN, maxmem=64 * 1024 * 1024,
    )
    encoded = f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64url(salt)}${_b64url(digest)}"
    _validate_password_hash(encoded)
    return encoded


def _validate_password_hash(encoded: str, session_secret: str | None = None) -> None:
    import base64
    parts = encoded.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        raise PasswordUpdateError("unsupported password hash format")
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        if not re.fullmatch(r"[A-Za-z0-9_-]+", parts[4]) or not re.fullmatch(r"[A-Za-z0-9_-]+", parts[5]):
            raise ValueError
        salt = base64.b64decode(parts[4] + "=" * (-len(parts[4]) % 4), altchars=b"-_", validate=True)
        digest = base64.b64decode(parts[5] + "=" * (-len(parts[5]) % 4), altchars=b"-_", validate=True)
        if _b64url(salt) != parts[4] or _b64url(digest) != parts[5]:
            raise ValueError
    except (ValueError, TypeError):
        raise PasswordUpdateError("invalid password hash format") from None
    if n not in {2**14, 2**15} or r != 8 or p != 1 or not 16 <= len(salt) <= 64 or not 32 <= len(digest) <= 64:
        raise PasswordUpdateError("password hash parameters are outside safe limits")
    if session_secret is not None and len(session_secret.encode("utf-8")) < 32:
        raise PasswordUpdateError("session secret is too short")


def _read_regular_auth_file(path: Path, *, expected_uid: int) -> tuple[bytes, os.stat_result]:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise PasswordUpdateError("authentication file is unavailable") from exc
    if (
        not stat.S_ISREG(info.st_mode)
        or stat.S_ISLNK(info.st_mode)
        or info.st_uid != expected_uid
        or stat.S_IMODE(info.st_mode) != 0o640
        or info.st_nlink != 1
    ):
        raise PasswordUpdateError("authentication file ownership or mode is unsafe")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (opened.st_dev, opened.st_ino, opened.st_uid, opened.st_gid, opened.st_mode) != (
            info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode
        ):
            raise PasswordUpdateError("authentication file changed while opening")
        chunks = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > 1024 * 1024:
                raise PasswordUpdateError("authentication file exceeds size limit")
            chunks.append(chunk)
        return b"".join(chunks), info
    finally:
        os.close(fd)


def update_auth_env(
    path: Path,
    password: str,
    confirmation: str,
    *,
    expected_uid: int = 0,
) -> Path:
    """Back up and atomically replace the hash while preserving unrelated settings."""
    if not secrets.compare_digest(password, confirmation):
        raise PasswordUpdateError("password confirmation does not match")
    encoded = _hash_password(password)
    original, info = _read_regular_auth_file(Path(path), expected_uid=expected_uid)
    try:
        text = original.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PasswordUpdateError("authentication file is not valid UTF-8") from exc
    lines = text.splitlines(keepends=True)
    hash_indexes = [i for i, line in enumerate(lines) if line.split("=", 1)[0].strip() == "AUTH_PASSWORD_HASH"]
    secret_values = [
        line.split("=", 1)[1].strip()
        for line in lines
        if line.split("=", 1)[0].strip() == "AUTH_SESSION_SECRET" and "=" in line
    ]
    if len(hash_indexes) != 1 or len(secret_values) != 1 or len(secret_values[0]) < 32:
        raise PasswordUpdateError("authentication file must contain one valid hash and session secret")
    _validate_password_hash("scrypt$16384$8$1$" + _b64url(b"0123456789abcdef") + "$" + _b64url(b"x" * 32), secret_values[0])
    old_line = lines[hash_indexes[0]]
    newline = "\r\n" if old_line.endswith("\r\n") else "\n" if old_line.endswith("\n") else ""
    lines[hash_indexes[0]] = "AUTH_PASSWORD_HASH=" + encoded + newline
    updated = "".join(lines).encode("utf-8")

    source = Path(path)
    backup = source.with_name(source.name + ".before-password-change-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + secrets.token_hex(4))
    if backup.exists() or backup.is_symlink():
        raise PasswordUpdateError("password backup already exists; manual review required")
    backup_fd = -1
    temp_path = None
    try:
        backup_fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        os.fchown(backup_fd, info.st_uid, info.st_gid)
        os.fchmod(backup_fd, 0o600)
        view = memoryview(original)
        while view:
            written = os.write(backup_fd, view)
            if written <= 0:
                raise PasswordUpdateError("short write while backing up authentication file")
            view = view[written:]
        os.fsync(backup_fd)
        os.close(backup_fd)
        backup_fd = -1

        fd, temp_name = tempfile.mkstemp(prefix=".auth-env-password-", dir=source.parent)
        temp_path = Path(temp_name)
        os.fchown(fd, info.st_uid, info.st_gid)
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        view = memoryview(updated)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise PasswordUpdateError("short write while updating authentication file")
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        current_info = os.lstat(source)
        if (current_info.st_dev, current_info.st_ino) != (info.st_dev, info.st_ino):
            raise PasswordUpdateError("authentication file changed before replacement")
        os.replace(temp_path, source)
        temp_path = None
        dir_fd = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        return backup
    except Exception:
        # Never remove a completed backup. Remove only an incomplete temp file.
        raise
    finally:
        if backup_fd >= 0:
            os.close(backup_fd)
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def main() -> int:
    if os.geteuid() != 0:
        print("请使用 sudo 运行此工具。", file=sys.stderr)
        return 1
    try:
        expected_gid = grp.getgrnam("binance-trader").gr_gid
        info = os.lstat(AUTH_ENV)
        if info.st_gid != expected_gid:
            raise PasswordUpdateError("authentication file group is not binance-trader")
        password = getpass.getpass("设置 PaperHarbor 登录密码（至少14位，不回显）: ")
        confirmation = getpass.getpass("再次输入确认: ")
        backup = update_auth_env(AUTH_ENV, password, confirmation, expected_uid=0)
        del password, confirmation
        print("PAPER_API_PASSWORD_HASH_UPDATED")
        print(f"保留的旧配置备份：{backup.name}")
        print("尚未重启 Paper API；需要在联合上线窗口内完成服务重启和登录验收。")
        return 0
    except (OSError, PasswordUpdateError, ValueError) as exc:
        print(f"密码更新失败：{type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
