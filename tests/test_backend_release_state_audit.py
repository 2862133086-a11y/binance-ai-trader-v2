from __future__ import annotations

import os
from pathlib import Path

import pytest

from deploy.backend_release_state_audit import (
    ReleaseAuditError,
    inspect_release_state,
)

RELEASE = "a" * 40 + "-123"


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "releases"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    return root


def _release(root: Path, name: str = RELEASE) -> None:
    (root / name).mkdir(mode=0o755)
    (root / name).chmod(0o755)


def test_reports_empty_release_root(tmp_path: Path):
    result = inspect_release_state(_root(tmp_path))
    assert result.status == "empty"
    assert result.active_release is None
    assert result.prepared_releases == ()
    assert result.findings == ()


def test_reports_prepared_release_without_activation(tmp_path: Path):
    root = _root(tmp_path)
    _release(root)
    result = inspect_release_state(root)
    assert result.status == "prepared_only"
    assert result.active_release is None
    assert result.prepared_releases == (RELEASE,)


def test_reports_healthy_active_release(tmp_path: Path):
    root = _root(tmp_path)
    _release(root)
    (root / "current").symlink_to(RELEASE)
    result = inspect_release_state(root)
    assert result.status == "active_pointer_valid"
    assert result.active_release == RELEASE
    assert result.findings == ()


def test_reports_stale_staging_as_recovery_required(tmp_path: Path):
    root = _root(tmp_path)
    staging = root / (".staging-" + "b" * 40 + "-124")
    staging.mkdir()
    result = inspect_release_state(root)
    assert result.status == "recovery_required"
    assert result.stale_staging == (staging.name,)


def test_reports_orphaned_temporary_pointer_as_recovery_required(tmp_path: Path):
    root = _root(tmp_path)
    temporary = root / (".current-1234-" + "c" * 16)
    temporary.symlink_to(RELEASE)
    result = inspect_release_state(root)
    assert result.status == "recovery_required"
    assert result.temporary_pointers == (temporary.name,)


def test_rejects_current_pointer_outside_release_namespace(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to("../../etc")
    result = inspect_release_state(root)
    assert result.status == "unsafe"
    assert "current_target_invalid" in result.findings


def test_rejects_current_pointer_to_missing_release(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE)
    result = inspect_release_state(root)
    assert result.status == "unsafe"
    assert "current_target_missing_or_unsafe" in result.findings


def test_rejects_regular_file_current_pointer(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").write_text("not a symlink", encoding="utf-8")
    result = inspect_release_state(root)
    assert result.status == "unsafe"
    assert "current_is_not_symlink" in result.findings


def test_rejects_unexpected_entries(tmp_path: Path):
    root = _root(tmp_path)
    (root / "unknown").write_text("unexpected", encoding="utf-8")
    result = inspect_release_state(root)
    assert result.status == "unsafe"
    assert "unexpected_entry:unknown" in result.findings


def test_rejects_unsafe_lock_file(tmp_path: Path):
    root = _root(tmp_path)
    lock = root / ".activation.lock"
    lock.write_text("bad", encoding="utf-8")
    lock.chmod(0o644)
    result = inspect_release_state(root)
    assert result.status == "unsafe"
    assert "unsafe_lock:.activation.lock" in result.findings


def test_rejects_symlinked_release_root(tmp_path: Path):
    root = _root(tmp_path)
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(OSError):
        inspect_release_state(alias)


def test_rejects_release_root_with_unsafe_mode(tmp_path: Path):
    root = _root(tmp_path)
    root.chmod(0o700)
    with pytest.raises(ReleaseAuditError, match="ownership or mode"):
        inspect_release_state(root)


def test_audit_does_not_modify_release_tree(tmp_path: Path):
    root = _root(tmp_path)
    _release(root)
    (root / "current").symlink_to(RELEASE)
    before = sorted((entry.name, entry.lstat().st_mode, entry.lstat().st_mtime_ns) for entry in root.iterdir())
    inspect_release_state(root)
    after = sorted((entry.name, entry.lstat().st_mode, entry.lstat().st_mtime_ns) for entry in root.iterdir())
    assert after == before
