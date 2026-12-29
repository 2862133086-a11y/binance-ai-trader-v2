#!/usr/bin/env python3
"""Create an immutable rollback snapshot from the currently running backend tree.

This root-only helper copies Python source only. It does not stop/restart services,
change systemd/Caddy, read environment files, or activate a new release.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import syslog
import tempfile

MAX_FILES = 500
MAX_TOTAL_BYTES = 64 * 1024 * 1024
ENTRYPOINT = "backend/api/server.py"
DEFAULT_SOURCE = Path("/opt/binance-ai-trader-v2")
DEFAULT_RELEASE_ROOT = Path("/opt/binance-backend/releases")


class BaselineError(RuntimeError):
    """The existing backend cannot be safely snapshotted."""


def _collect(source_root: Path) -> list[tuple[str, bytes]]:
    if source_root.is_symlink() or not source_root.is_dir():
        raise BaselineError("source root must be a real directory")
    backend = source_root / "backend"
    if backend.is_symlink() or not backend.is_dir():
        raise BaselineError("backend source directory is unavailable")
    entries: list[tuple[str, bytes]] = []
    total = 0
    for current, dirs, files in os.walk(backend, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in list(dirs):
            item = current_path / name
            if item.is_symlink():
                raise BaselineError("backend source contains a symlink")
            if name == "__pycache__":
                dirs.remove(name)
        for name in files:
            path = current_path / name
            if path.is_symlink():
                raise BaselineError("backend source contains a symlink")
            if path.suffix != ".py":
                continue
            relative = path.relative_to(source_root).as_posix()
            pure = PurePosixPath(relative)
            if (
                pure.is_absolute()
                or any(part in {"", ".", ".."} for part in pure.parts)
                or len(relative.encode("utf-8")) > 240
            ):
                raise BaselineError("backend source path is unsafe")
            info = os.lstat(path)
            if not stat.S_ISREG(info.st_mode) or info.st_size < 0:
                raise BaselineError("backend source contains a special file")
            content = path.read_bytes()
            if len(content) != info.st_size:
                raise BaselineError("backend source changed while being read")
            total += len(content)
            if total > MAX_TOTAL_BYTES:
                raise BaselineError("backend baseline exceeds byte limit")
            entries.append((relative, content))
            if len(entries) > MAX_FILES:
                raise BaselineError("backend baseline exceeds file-count limit")
    entries.sort(key=lambda item: item[0])
    if not entries or ENTRYPOINT not in {path for path, _ in entries}:
        raise BaselineError("existing Paper API entrypoint is missing")
    return entries


def create_baseline(
    source_root: Path = DEFAULT_SOURCE,
    release_root: Path = DEFAULT_RELEASE_ROOT,
    *,
    expected_uid: int | None = None,
) -> Path:
    if os.geteuid() != 0:
        raise BaselineError("baseline snapshot must run as root")
    source_root = Path(source_root)
    release_root = Path(release_root)
    entries = _collect(source_root)

    digest = hashlib.sha256()
    digest.update(b"paper-api-baseline-v1\0")
    for relative, content in entries:
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(content).digest())
    release_id = digest.hexdigest()[:40]
    release_name = f"{release_id}-1"

    if expected_uid is None:
        expected_uid = os.geteuid()
    root_fd = os.open(
        release_root,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
    )
    try:
        root_info = os.fstat(root_fd)
        if (
            not stat.S_ISDIR(root_info.st_mode)
            or root_info.st_uid != expected_uid
            or stat.S_IMODE(root_info.st_mode) != 0o755
        ):
            raise BaselineError("release root ownership or mode is unsafe")
        for name in ("current", "pending", release_name):
            try:
                os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise BaselineError("current, pending, or baseline release already exists")

        staging = tempfile.mkdtemp(prefix=".baseline-staging-", dir=release_root)
        staging_path = Path(staging)
        published = False
        try:
            os.chmod(staging_path, 0o700)
            for relative, content in entries:
                destination = staging_path / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("xb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(destination, 0o644)
            for current, dirs, _ in os.walk(staging_path, topdown=False):
                for name in dirs:
                    os.chmod(Path(current) / name, 0o755)
                os.chmod(current, 0o755)
                directory_fd = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            os.rename(staging_path, release_root / release_name)
            published = True
            os.fsync(root_fd)
            os.symlink(release_name, "current", dir_fd=root_fd)
            os.fsync(root_fd)
        finally:
            if not published:
                shutil.rmtree(staging_path, ignore_errors=True)
    finally:
        os.close(root_fd)

    syslog.openlog(ident="paper-api-baseline", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=create-baseline result=success files={len(entries)} id={release_id}")
    return release_root / release_name


def main() -> int:
    try:
        result = create_baseline()
    except (OSError, BaselineError):
        print("PAPER_API_BASELINE_FAILED", flush=True)
        return 1
    print(f"PAPER_API_BASELINE_CREATED files={len(list(result.rglob('*.py')))}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
