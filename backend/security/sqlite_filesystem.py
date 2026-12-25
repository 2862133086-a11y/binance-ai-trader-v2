"""Fail-closed filesystem boundary for SQLite files used by paper-account state.

SQLite WAL databases are supported only on local filesystems. A shared SQLite
file is not a distributed lock or a safe multi-host coordination mechanism.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


_LOCAL_FILESYSTEMS = {
    "ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs",
    "tmpfs", "ramfs", "overlay", "aufs",
}
_NETWORK_FILESYSTEMS = {
    "nfs", "nfs4", "cifs", "smb3", "9p", "ceph", "glusterfs",
    "afs", "sshfs", "davfs",
}


def _unescape_mount_field(value: str) -> str:
    return (
        value.replace(r"\\040", " ")
        .replace(r"\\011", "\t")
        .replace(r"\\012", "\n")
        .replace(r"\\134", "\\")
    )


def assert_local_sqlite_filesystem(
    database_path: str | os.PathLike[str],
    *,
    enabled: bool | None = None,
    mountinfo_text: str | None = None,
) -> str | None:
    """Reject network/unknown filesystems when production policy is enabled.

    The guard is deliberately opt-in for developer/test compatibility. The
    production systemd units enable it. It does not provide cross-host locking;
    it prevents accidentally placing SQLite WAL state on known shared mounts.
    """
    if enabled is None:
        raw = os.getenv("PAPER_REQUIRE_LOCAL_SQLITE_FILESYSTEM", "false")
        if not isinstance(raw, str) or raw.strip().lower() not in {"true", "false"}:
            raise ValueError(
                "PAPER_REQUIRE_LOCAL_SQLITE_FILESYSTEM必须明确设置为true或false"
            )
        enabled = raw.strip().lower() == "true"
    if not isinstance(enabled, bool):
        raise ValueError("enabled必须是布尔值")
    if not enabled or str(database_path) == ":memory:":
        return None
    if sys.platform != "linux":
        raise RuntimeError(
            "生产SQLite本地文件系统校验仅支持Linux；拒绝启用账户写入"
        )

    path = Path(database_path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    # The database may not exist yet; its parent must exist after the caller's
    # normal directory-creation step.
    parent = path.parent.resolve(strict=True)
    target = parent / path.name
    try:
        if target.is_symlink():
            raise RuntimeError("SQLite数据库文件不能是符号链接")
    except OSError:
        raise RuntimeError("无法安全检查SQLite数据库路径") from None

    if mountinfo_text is None:
        try:
            mountinfo_text = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
        except OSError:
            raise RuntimeError("无法读取Linux mountinfo，拒绝启用SQLite账户写入") from None

    matches: list[tuple[int, str, str]] = []
    for line in mountinfo_text.splitlines():
        if " - " not in line:
            continue
        left, right = line.split(" - ", 1)
        left_fields = left.split()
        right_fields = right.split()
        if len(left_fields) < 5 or not right_fields:
            continue
        mountpoint = Path(_unescape_mount_field(left_fields[4]))
        fs_type = right_fields[0].lower()
        try:
            if os.path.commonpath((str(target), str(mountpoint))) == str(mountpoint):
                matches.append((len(str(mountpoint)), fs_type, str(mountpoint)))
        except ValueError:
            continue

    if not matches:
        raise RuntimeError("无法确定SQLite数据库所在挂载点，拒绝启用账户写入")
    _, fs_type, _ = max(matches, key=lambda item: item[0])
    if fs_type in _NETWORK_FILESYSTEMS or fs_type not in _LOCAL_FILESYSTEMS:
        raise RuntimeError(
            f"SQLite账户数据库必须位于受支持的本地文件系统；当前文件系统：{fs_type}"
        )
    return fs_type
