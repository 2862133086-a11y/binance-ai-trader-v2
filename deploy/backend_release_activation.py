"""Atomic activation of a prepared backend release with health-gated rollback.

This module is an offline deployment primitive. The caller supplies a bounded
callback that restarts the service against the selected release and checks health.
It does not invoke systemd, edit service files, or make network requests itself.
"""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import re
import secrets
import stat
from typing import Callable

_RELEASE_NAME = re.compile(r"^[a-f0-9]{40}-[1-9][0-9]{0,18}$")
CURRENT_NAME = "current"
LOCK_NAME = ".activation.lock"


class ActivationError(RuntimeError):
    """Activation or rollback could not be completed safely."""


@dataclass(frozen=True)
class ActivationResult:
    previous_release: str | None
    active_release: str | None
    rolled_back: bool
    healthy: bool


def _check_release_name(name: str) -> None:
    if not isinstance(name, str) or not _RELEASE_NAME.fullmatch(name):
        raise ActivationError("release name is invalid")


def _open_release_root(path: Path) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY)
    info = os.fstat(fd)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o755
    ):
        os.close(fd)
        raise ActivationError("release root ownership or mode is unsafe")
    return fd


def _validate_release_at(root_fd: int, name: str) -> None:
    _check_release_name(name)
    fd = os.open(
        name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
        dir_fd=root_fd,
    )
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o755
        ):
            raise ActivationError("release directory ownership or mode is unsafe")
    finally:
        os.close(fd)


def _read_current(root_fd: int) -> str | None:
    try:
        info = os.stat(CURRENT_NAME, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISLNK(info.st_mode):
        raise ActivationError("current must be a symlink or absent")
    target = os.readlink(CURRENT_NAME, dir_fd=root_fd)
    _check_release_name(target)
    _validate_release_at(root_fd, target)
    return target


def _set_current(root_fd: int, release_name: str | None) -> None:
    if release_name is None:
        try:
            os.unlink(CURRENT_NAME, dir_fd=root_fd)
        except FileNotFoundError:
            pass
        os.fsync(root_fd)
        return
    _check_release_name(release_name)
    _validate_release_at(root_fd, release_name)
    temporary = f".current-{os.getpid()}-{secrets.token_hex(8)}"
    try:
        os.symlink(release_name, temporary, dir_fd=root_fd)
        os.replace(
            temporary,
            CURRENT_NAME,
            src_dir_fd=root_fd,
            dst_dir_fd=root_fd,
        )
        os.fsync(root_fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=root_fd)
        except FileNotFoundError:
            pass


def _restore_current_verified(root_fd: int, release_name: str | None) -> None:
    """Restore and durably verify a prior pointer, recovering from post-replace fsync errors."""
    try:
        _set_current(root_fd, release_name)
    except OSError as first_error:
        try:
            if _read_current(root_fd) != release_name:
                _set_current(root_fd, release_name)
            if _read_current(root_fd) != release_name:
                raise ActivationError("restored current pointer does not match prior release")
            # A replace/unlink may have succeeded before its directory fsync failed.
            os.fsync(root_fd)
        except Exception as recovery_error:
            raise ActivationError("prior current pointer could not be durably restored") from recovery_error
    if _read_current(root_fd) != release_name:
        raise ActivationError("restored current pointer does not match prior release")
    try:
        os.fsync(root_fd)
    except OSError as exc:
        raise ActivationError("prior current pointer durability could not be verified") from exc


def activate_release(
    release_root: Path,
    release_name: str,
    *,
    restart_and_check: Callable[[str | None], bool],
) -> ActivationResult:
    """Switch current atomically, check health, and restore the prior target on failure.

    restart_and_check receives the selected release name (or None when no release
    should be active). It must perform a bounded service restart/stop and health
    check, returning True only when the requested state is healthy.
    """
    _check_release_name(release_name)
    root_fd = _open_release_root(Path(release_root))
    lock_fd = -1
    try:
        lock_fd = os.open(
            LOCK_NAME,
            os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
            dir_fd=root_fd,
        )
        lock_info = os.fstat(lock_fd)
        if (
            not stat.S_ISREG(lock_info.st_mode)
            or lock_info.st_uid != os.geteuid()
            or stat.S_IMODE(lock_info.st_mode) != 0o600
            or lock_info.st_nlink != 1
        ):
            raise ActivationError("activation lock identity is unsafe")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        _validate_release_at(root_fd, release_name)
        previous = _read_current(root_fd)
        if previous == release_name:
            raise ActivationError("release is already active")

        try:
            _set_current(root_fd, release_name)
        except OSError as switch_error:
            # os.replace may have succeeded even when the following directory
            # fsync failed. Inspect the pointer and restore it before returning.
            try:
                current_after_error = _read_current(root_fd)
                if current_after_error == release_name:
                    _restore_current_verified(root_fd, previous)
                    if restart_and_check(previous) is not True:
                        raise ActivationError("switch durability failed and prior release is unhealthy")
                elif current_after_error != previous:
                    raise ActivationError("current pointer changed unexpectedly during activation")
            except Exception as rollback_error:
                raise ActivationError("activation pointer update failed and recovery was not verified") from rollback_error
            raise ActivationError("activation pointer durability failed; prior target restored") from switch_error
        try:
            healthy = restart_and_check(release_name) is True
        except Exception:
            healthy = False
        if healthy:
            return ActivationResult(previous, release_name, False, True)

        # Restore and durably verify the prior pointer before checking its service.
        _restore_current_verified(root_fd, previous)
        try:
            rollback_healthy = restart_and_check(previous) is True
        except Exception:
            rollback_healthy = False
        if not rollback_healthy:
            raise ActivationError("activation failed and rollback health check failed")
        return ActivationResult(previous, previous, True, False)
    except OSError as exc:
        raise ActivationError("activation filesystem operation failed closed") from exc
    finally:
        if lock_fd >= 0:
            os.close(lock_fd)
        os.close(root_fd)
