"""Read-only audit of backend release state after interruption or restart.

This module reports filesystem state only. It never repairs pointers, removes staging
entries, acquires deployment locks, restarts services, or changes production state.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat

_RELEASE_NAME = re.compile(r"^[a-f0-9]{40}-[1-9][0-9]{0,18}$")
_STAGING_NAME = re.compile(r"^\.staging-([a-f0-9]{40})-([1-9][0-9]{0,18})$")
_TEMP_CURRENT_NAME = re.compile(r"^\.current-[0-9]+-[a-f0-9]{16}$")
_LOCK_NAMES = (".prepare.lock", ".activation.lock")


class ReleaseAuditError(RuntimeError):
    """Release state could not be inspected safely."""


@dataclass(frozen=True)
class ReleaseState:
    status: str
    active_release: str | None
    prepared_releases: tuple[str, ...]
    stale_staging: tuple[str, ...]
    temporary_pointers: tuple[str, ...]
    findings: tuple[str, ...]


def _open_root(path: Path) -> int:
    fd = os.open(
        path,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
    )
    info = os.fstat(fd)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o755
    ):
        os.close(fd)
        raise ReleaseAuditError("release root ownership or mode is unsafe")
    return fd


def _check_lock(root_fd: int, name: str, findings: list[str]) -> None:
    try:
        info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
    ):
        findings.append(f"unsafe_lock:{name}")


def inspect_release_state(release_root: Path) -> ReleaseState:
    """Inspect release root without modifying it or invoking service operations.

    Status values:
      - active_pointer_valid: current points to a prepared release; this does not assert service health.
      - prepared_only: valid releases exist but current is absent.
      - empty: no releases and no current pointer exist.
      - recovery_required: stale staging or temporary pointer entries exist.
      - unsafe: an invalid entry, lock, or current pointer was found.
    """
    root_fd = _open_root(Path(release_root))
    try:
        names = set(os.listdir(root_fd))
        findings: list[str] = []
        releases: list[str] = []
        stale_staging: list[str] = []
        temporary_pointers: list[str] = []

        for lock_name in _LOCK_NAMES:
            _check_lock(root_fd, lock_name, findings)

        for name in sorted(names):
            if name in {"current", *_LOCK_NAMES}:
                continue
            if _STAGING_NAME.fullmatch(name):
                info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    stale_staging.append(name)
                else:
                    findings.append(f"staging_entry_not_directory:{name}")
                continue
            if _TEMP_CURRENT_NAME.fullmatch(name):
                info = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if stat.S_ISLNK(info.st_mode):
                    temporary_pointers.append(name)
                else:
                    findings.append(f"temporary_pointer_not_symlink:{name}")
                continue
            if _RELEASE_NAME.fullmatch(name):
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
                        findings.append(f"unsafe_release_directory:{name}")
                    else:
                        releases.append(name)
                finally:
                    os.close(fd)
                continue
            findings.append(f"unexpected_entry:{name}")

        active_release: str | None = None
        try:
            current_info = os.stat("current", dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            current_info = None
        if current_info is not None:
            if not stat.S_ISLNK(current_info.st_mode):
                findings.append("current_is_not_symlink")
            else:
                target = os.readlink("current", dir_fd=root_fd)
                if not _RELEASE_NAME.fullmatch(target):
                    findings.append("current_target_invalid")
                elif target not in releases:
                    findings.append("current_target_missing_or_unsafe")
                else:
                    active_release = target

        if findings:
            status = "unsafe"
        elif stale_staging or temporary_pointers:
            status = "recovery_required"
        elif active_release is not None:
            status = "active_pointer_valid"
        elif releases:
            status = "prepared_only"
        else:
            status = "empty"

        return ReleaseState(
            status=status,
            active_release=active_release,
            prepared_releases=tuple(releases),
            stale_staging=tuple(stale_staging),
            temporary_pointers=tuple(temporary_pointers),
            findings=tuple(findings),
        )
    finally:
        os.close(root_fd)
