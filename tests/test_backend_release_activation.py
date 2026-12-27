from __future__ import annotations

import os
from pathlib import Path

import pytest

from deploy.backend_release_activation import (
    ActivationError,
    activate_release,
)


COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
RELEASE_A = f"{COMMIT_A}-1001"
RELEASE_B = f"{COMMIT_B}-1002"


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "releases"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    for name in (RELEASE_A, RELEASE_B):
        release = root / name
        release.mkdir(mode=0o755)
        release.chmod(0o755)
    return root


def test_activates_release_after_health_check(tmp_path: Path):
    root = _root(tmp_path)
    calls: list[str | None] = []

    def check(target: str | None) -> bool:
        calls.append(target)
        return True

    result = activate_release(root, RELEASE_A, restart_and_check=check)

    assert result.previous_release is None
    assert result.active_release == RELEASE_A
    assert result.rolled_back is False
    assert result.healthy is True
    assert os.readlink(root / "current") == RELEASE_A
    assert calls == [RELEASE_A]


def test_failed_health_check_atomically_restores_previous_release(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE_A)
    calls: list[str | None] = []

    def check(target: str | None) -> bool:
        calls.append(target)
        return target == RELEASE_A

    result = activate_release(root, RELEASE_B, restart_and_check=check)

    assert result.previous_release == RELEASE_A
    assert result.active_release == RELEASE_A
    assert result.rolled_back is True
    assert result.healthy is False
    assert os.readlink(root / "current") == RELEASE_A
    assert calls == [RELEASE_B, RELEASE_A]


def test_failed_first_activation_removes_current_pointer(tmp_path: Path):
    root = _root(tmp_path)
    calls: list[str | None] = []

    def check(target: str | None) -> bool:
        calls.append(target)
        return target is None

    result = activate_release(root, RELEASE_A, restart_and_check=check)

    assert result.previous_release is None
    assert result.active_release is None
    assert result.rolled_back is True
    assert result.healthy is False
    assert not (root / "current").exists()
    assert calls == [RELEASE_A, None]


def test_rollback_health_failure_raises_and_leaves_previous_pointer(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE_A)

    def check(target: str | None) -> bool:
        return False

    with pytest.raises(ActivationError, match="rollback health check failed"):
        activate_release(root, RELEASE_B, restart_and_check=check)

    assert os.readlink(root / "current") == RELEASE_A


def test_rejects_regular_file_current_pointer(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").write_text("not a symlink", encoding="utf-8")

    with pytest.raises(ActivationError, match="current must be a symlink"):
        activate_release(root, RELEASE_A, restart_and_check=lambda _: True)


def test_rejects_current_symlink_outside_release_namespace(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to("../../etc")

    with pytest.raises(ActivationError, match="release name is invalid"):
        activate_release(root, RELEASE_A, restart_and_check=lambda _: True)


def test_rejects_symlinked_release_directory(tmp_path: Path):
    root = _root(tmp_path)
    (root / RELEASE_B).rmdir()
    (root / RELEASE_B).symlink_to(RELEASE_A, target_is_directory=True)

    with pytest.raises(ActivationError, match="activation filesystem operation failed closed"):
        activate_release(root, RELEASE_B, restart_and_check=lambda _: True)


def test_callback_exception_triggers_rollback(tmp_path: Path):
    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE_A)
    calls: list[str | None] = []

    def check(target: str | None) -> bool:
        calls.append(target)
        if target == RELEASE_B:
            raise RuntimeError("simulated service restart failure")
        return True

    result = activate_release(root, RELEASE_B, restart_and_check=check)

    assert result.rolled_back is True
    assert os.readlink(root / "current") == RELEASE_A
    assert calls == [RELEASE_B, RELEASE_A]


def test_rollback_recovers_when_restore_replace_succeeds_but_fsync_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import deploy.backend_release_activation as activation

    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE_A)
    original_fsync = activation.os.fsync
    calls = 0

    def fail_rollback_fsync(fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated rollback directory fsync failure")
        original_fsync(fd)

    monkeypatch.setattr(activation.os, "fsync", fail_rollback_fsync)
    checked: list[str | None] = []

    def check(target: str | None) -> bool:
        checked.append(target)
        return target == RELEASE_A

    result = activate_release(root, RELEASE_B, restart_and_check=check)

    assert result.rolled_back is True
    assert result.active_release == RELEASE_A
    assert os.readlink(root / "current") == RELEASE_A
    assert calls >= 3
    assert checked == [RELEASE_B, RELEASE_A]


def test_directory_fsync_failure_after_pointer_replace_restores_previous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import deploy.backend_release_activation as activation

    root = _root(tmp_path)
    (root / "current").symlink_to(RELEASE_A)
    original_fsync = activation.os.fsync
    calls = 0

    def fail_first_fsync(fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OSError("simulated directory fsync failure")
        original_fsync(fd)

    monkeypatch.setattr(activation.os, "fsync", fail_first_fsync)
    checked: list[str | None] = []

    def check(target: str | None) -> bool:
        checked.append(target)
        return target == RELEASE_A

    with pytest.raises(ActivationError, match="prior target restored"):
        activate_release(root, RELEASE_B, restart_and_check=check)

    assert os.readlink(root / "current") == RELEASE_A
    assert checked == [RELEASE_A]
