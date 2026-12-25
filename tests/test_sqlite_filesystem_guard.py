"""Production SQLite path policy tests."""
from pathlib import Path

import pytest

from backend.security.sqlite_filesystem import assert_local_sqlite_filesystem


def _mountinfo(mountpoint: Path, fs_type: str) -> str:
    escaped = str(mountpoint).replace("\\", r"\\134").replace(" ", r"\\040")
    return f"36 25 0:32 / {escaped} rw,relatime - {fs_type} /dev/test rw"


def test_local_filesystem_policy_accepts_supported_local_mount(tmp_path):
    assert assert_local_sqlite_filesystem(
        tmp_path / "paper.sqlite3",
        enabled=True,
        mountinfo_text=_mountinfo(tmp_path, "ext4"),
    ) == "ext4"


@pytest.mark.parametrize("fs_type", ["nfs", "nfs4", "cifs", "9p", "sshfs"])
def test_local_filesystem_policy_rejects_shared_or_network_mounts(tmp_path, fs_type):
    with pytest.raises(RuntimeError, match="本地文件系统"):
        assert_local_sqlite_filesystem(
            tmp_path / "paper.sqlite3",
            enabled=True,
            mountinfo_text=_mountinfo(tmp_path, fs_type),
        )


def test_local_filesystem_policy_rejects_unknown_mount_type(tmp_path):
    with pytest.raises(RuntimeError, match="本地文件系统"):
        assert_local_sqlite_filesystem(
            tmp_path / "paper.sqlite3",
            enabled=True,
            mountinfo_text=_mountinfo(tmp_path, "fuse.unknown"),
        )


def test_local_filesystem_policy_rejects_database_symlink(tmp_path):
    actual = tmp_path / "actual.sqlite3"
    actual.touch()
    alias = tmp_path / "paper.sqlite3"
    alias.symlink_to(actual)
    with pytest.raises(RuntimeError, match="符号链接"):
        assert_local_sqlite_filesystem(
            alias,
            enabled=True,
            mountinfo_text=_mountinfo(tmp_path, "ext4"),
        )


def test_local_filesystem_policy_is_opt_in_for_development(tmp_path):
    assert assert_local_sqlite_filesystem(
        tmp_path / "paper.sqlite3", enabled=False,
    ) is None


def test_local_filesystem_policy_rejects_ambiguous_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("PAPER_REQUIRE_LOCAL_SQLITE_FILESYSTEM", "sometimes")
    with pytest.raises(ValueError, match="明确设置"):
        assert_local_sqlite_filesystem(tmp_path / "paper.sqlite3")
