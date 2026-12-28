#!/usr/bin/env python3
"""One-time, hash-pinned upgrade of the isolated altcoin research root installer.

Run from a verified repository checkout as root:
  sudo python3 scripts/upgrade_altcoin_research_installer_once.py
This changes only /usr/local/sbin/binance-altcoin-research-install.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import sys
import tempfile

TARGET = Path("/usr/local/sbin/binance-altcoin-research-install")
SOURCE = Path(__file__).resolve().parents[1] / "deploy/binance_altcoin_research_installer.py"
BACKUP_DIR = Path("/var/backups")
# Accepted prior installer versions: original bootstrap and the PR #235 upgrade.
OLD_GIT_BLOBS = (
    "f8f3508165d85adf2211c0b69d0fcf52e44c25db",
    "d319c87ee54d14c27e350008fa95e7f546191f9b",
)
NEW_GIT_BLOB = "53ee9bc1ae286c2588cd1e61ed850f5c6a01a333"
EXPECTED_MODE = 0o755


def git_blob_sha(data: bytes) -> str:
    header = b"blob " + str(len(data)).encode("ascii") + b"\0"
    return hashlib.sha1(header + data).hexdigest()


def read_regular(path: Path) -> tuple[bytes, os.stat_result]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError(f"拒绝非普通文件或硬链接：{path}")
        chunks = []
        while True:
            chunk = os.read(fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
        return b"".join(chunks), info
    finally:
        os.close(fd)


def require_root_owned_file(info: os.stat_result, path: Path) -> None:
    if info.st_uid != 0 or info.st_gid != 0 or stat.S_IMODE(info.st_mode) != EXPECTED_MODE:
        raise RuntimeError(f"目标属主/属组/权限不符合 root:root 0755：{path}")


def write_exclusive(path: Path, data: bytes, mode: int) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, mode)
    try:
        os.fchown(fd, 0, 0)
        os.fchmod(fd, mode)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_install(data: bytes, target: Path) -> None:
    fd, temporary = tempfile.mkstemp(prefix=".altcoin-installer-upgrade.", dir=target.parent)
    temp_path = Path(temporary)
    try:
        os.fchown(fd, 0, 0)
        os.fchmod(fd, EXPECTED_MODE)
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(temp_path, target)
        directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def main() -> int:
    if os.geteuid() != 0:
        print("必须以 root 运行；未作任何修改。", file=sys.stderr)
        return 2

    source_data, source_info = read_regular(SOURCE)
    if source_info.st_uid != os.geteuid() and source_info.st_uid != 0:
        raise RuntimeError("源码文件属主异常。")
    if git_blob_sha(source_data) != NEW_GIT_BLOB:
        raise RuntimeError("仓库安装器不是审核通过的精确版本；拒绝升级。")
    compile(source_data, str(SOURCE), "exec")

    target_data, target_info = read_regular(TARGET)
    require_root_owned_file(target_info, TARGET)
    current_hash = git_blob_sha(target_data)
    if current_hash == NEW_GIT_BLOB:
        print("安装器已是目标版本；无需修改。")
        return 0
    if current_hash not in OLD_GIT_BLOBS:
        raise RuntimeError(f"现场安装器 SHA 不在允许升级范围内（{current_hash}）；拒绝覆盖。")

    backup_info = os.lstat(BACKUP_DIR)
    if (
        not stat.S_ISDIR(backup_info.st_mode)
        or backup_info.st_uid != 0
        or (stat.S_IMODE(backup_info.st_mode) & 0o022)
    ):
        raise RuntimeError("备份目录 /var/backups 不安全；拒绝升级。")

    # Re-check the live target immediately before creating the backup/replacing it.
    current_data, current_info = read_regular(TARGET)
    require_root_owned_file(current_info, TARGET)
    if (current_info.st_dev, current_info.st_ino) != (target_info.st_dev, target_info.st_ino):
        raise RuntimeError("目标文件在检查后发生变化；拒绝升级。")
    if git_blob_sha(current_data) not in OLD_GIT_BLOBS:
        raise RuntimeError("目标文件内容在检查后发生变化；拒绝升级。")

    fd, backup_name = tempfile.mkstemp(prefix="binance-altcoin-research-install.", suffix=".bak", dir=BACKUP_DIR)
    os.close(fd)
    backup = Path(backup_name)
    backup.unlink()
    write_exclusive(backup, target_data, 0o600)

    try:
        atomic_install(source_data, TARGET)
        installed, installed_info = read_regular(TARGET)
        require_root_owned_file(installed_info, TARGET)
        if git_blob_sha(installed) != NEW_GIT_BLOB:
            raise RuntimeError("替换后 SHA 校验失败。")
    except Exception:
        # Restore only from the just-created root-owned backup.
        backup_data, backup_stat = read_regular(backup)
        if backup_stat.st_uid != 0 or backup_stat.st_gid != 0 or stat.S_IMODE(backup_stat.st_mode) != 0o600:
            raise RuntimeError(f"升级失败且备份校验异常；请保留现场并人工检查：{backup}")
        atomic_install(backup_data, TARGET)
        raise

    print(f"升级成功：{current_hash} -> {NEW_GIT_BLOB}")
    print(f"root-only 备份：{backup}")
    print("仅替换了 /usr/local/sbin/binance-altcoin-research-install；未重启服务或修改其他配置。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"升级终止：{exc}", file=sys.stderr)
        raise SystemExit(1)
