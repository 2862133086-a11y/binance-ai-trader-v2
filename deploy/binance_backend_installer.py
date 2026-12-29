"""Prepare a signed backend release in an isolated, inactive release directory.

This root-only installer deliberately does not switch a live pointer, edit service
configuration, restart systemd, or touch the trading runtime.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
from pathlib import Path, PurePosixPath
import pwd
import shutil
import stat
import syslog

from deploy.backend_release_bundle import MAX_BUNDLE, _read_tar_members
from deploy.backend_release_trust import (
    TrustError,
    claim_release_once,
    load_trusted_keys,
)
from deploy.paper_api_release_policy import (
    CLOSURE_PATH,
    verify_paper_api_with_trusted_keys,
)

INCOMING_DIR = Path("/var/lib/binance-paper-api-deploy/incoming")
BUNDLE_NAME = "bundle.tar"
TRUST_STORE = Path("/etc/binance-paper-api-deploy/trusted-keys.json")
REPLAY_STATE = Path("/var/lib/binance-paper-api-deploy/state")
RELEASE_ROOT = Path("/opt/binance-backend/releases")
MAX_BUNDLE_BYTES = MAX_BUNDLE


class InstallError(RuntimeError):
    """A signed release could not be safely prepared."""


def _audit(result: str, commit: str = "-") -> None:
    syslog.openlog(ident="binance-backend-install", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=prepare-release result={result} commit={commit}")


def _open_directory(path: Path, *, uid: int, gid: int | None, mode: int) -> int:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY)
    info = os.fstat(fd)
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != uid
        or (gid is not None and info.st_gid != gid)
        or stat.S_IMODE(info.st_mode) != mode
    ):
        os.close(fd)
        raise InstallError("directory ownership or mode is unsafe")
    return fd


def _read_incoming_bundle(incoming_dir: Path, *, expected_uid: int, expected_gid: int) -> bytes:
    directory_fd = _open_directory(incoming_dir, uid=expected_uid, gid=expected_gid, mode=0o700)
    try:
        fd = os.open(
            BUNDLE_NAME,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory_fd,
        )
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != expected_uid
                or info.st_gid != expected_gid
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_nlink != 1
                or info.st_size < 1
                or info.st_size > MAX_BUNDLE_BYTES
            ):
                raise InstallError("incoming bundle identity or size is unsafe")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, min(1024 * 1024, MAX_BUNDLE_BYTES + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BUNDLE_BYTES:
                    raise InstallError("incoming bundle exceeds size limit")
                chunks.append(chunk)
            if total != info.st_size:
                raise InstallError("incoming bundle changed while being read")
            return b"".join(chunks)
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)


def _write_file_at(directory_fd: int, name: str, content: bytes) -> None:
    fd = os.open(
        name,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC | os.O_NOFOLLOW,
        0o600,
        dir_fd=directory_fd,
    )
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
            raise InstallError("staging file identity is unsafe")
        view = memoryview(content)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise InstallError("short write while staging release")
            view = view[written:]
        os.fchmod(fd, 0o644)
        os.fsync(fd)
    finally:
        os.close(fd)


def _stage_files(release_root_fd: int, staging_name: str, files: dict[str, bytes]) -> None:
    os.mkdir(staging_name, 0o700, dir_fd=release_root_fd)
    stage_fd = os.open(
        staging_name,
        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
        dir_fd=release_root_fd,
    )
    try:
        for relative_name, content in sorted(files.items()):
            parts = PurePosixPath(relative_name).parts
            parent_fd = os.dup(stage_fd)
            try:
                for component in parts[:-1]:
                    try:
                        os.mkdir(component, 0o700, dir_fd=parent_fd)
                    except FileExistsError:
                        pass
                    next_fd = os.open(
                        component,
                        os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
                        dir_fd=parent_fd,
                    )
                    os.close(parent_fd)
                    parent_fd = next_fd
                _write_file_at(parent_fd, parts[-1], content)
            finally:
                os.close(parent_fd)
        # Normalize all directories to fixed, non-writable-by-group modes.
        def normalize(fd: int) -> None:
            os.fchmod(fd, 0o755)
            for name in os.listdir(fd):
                child = os.open(
                    name,
                    os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_DIRECTORY,
                    dir_fd=fd,
                ) if _is_directory_at(fd, name) else -1
                if child >= 0:
                    try:
                        normalize(child)
                        os.fsync(child)
                    finally:
                        os.close(child)
        normalize(stage_fd)
        os.fsync(stage_fd)
    finally:
        os.close(stage_fd)


def _is_directory_at(directory_fd: int, name: str) -> bool:
    try:
        return stat.S_ISDIR(os.stat(name, dir_fd=directory_fd, follow_symlinks=False).st_mode)
    except FileNotFoundError:
        return False


def prepare_release(
    bundle: bytes,
    *,
    trust_store: Path,
    replay_state: Path,
    release_root: Path,
) -> Path:
    """Verify, consume the run ID, and atomically publish an inactive release."""
    try:
        keys = load_trusted_keys(trust_store, expected_uid=os.geteuid())
        key_id, verified = verify_paper_api_with_trusted_keys(bundle, keys)
    except TrustError as exc:
        raise InstallError("release signature or trust verification failed") from exc
    manifest = verified.manifest
    commit = manifest["commit"]
    run_id = manifest["workflow_run_id"]
    envelope = _read_tar_members(
        bundle, compressed=False, allowed_count=3, allow_directories=False,
        max_file_bytes=MAX_BUNDLE_BYTES,
    )
    files = _read_tar_members(
        envelope["backend.tar.gz"], compressed=True, allowed_count=2200
    )
    expected_files = {item.path: (item.size, item.sha256) for item in verified.files}
    if set(files) != set(expected_files):
        raise InstallError("verified file inventory changed before staging")
    for name, data in files.items():
        if expected_files[name] != (len(data), hashlib.sha256(data).hexdigest()):
            raise InstallError("verified file content changed before staging")
    # The signed closure document is an installation contract, not runtime code.
    files.pop(CLOSURE_PATH)
    release_root_fd = _open_directory(release_root, uid=os.geteuid(), gid=None, mode=0o755)
    lock_fd = -1
    staging_name = f".staging-{commit}-{run_id}"
    release_name = f"{commit}-{run_id}"
    published = False
    try:
        lock_fd = os.open(
            ".prepare.lock",
            os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
            dir_fd=release_root_fd,
        )
        lock_info = os.fstat(lock_fd)
        if not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != os.geteuid() or stat.S_IMODE(lock_info.st_mode) != 0o600 or lock_info.st_nlink != 1:
            raise InstallError("release lock identity is unsafe")
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            os.stat(release_name, dir_fd=release_root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise InstallError("release already exists")
        try:
            os.stat(staging_name, dir_fd=release_root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise InstallError("stale staging directory exists; manual review required")

        try:
            os.stat("pending", dir_fd=release_root_fd, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise InstallError("another release is already pending activation")
        _stage_files(release_root_fd, staging_name, files)
        # Consume replay identity only after the complete staged tree is durable.
        claim_release_once(
            replay_state,
            key_id=key_id,
            workflow_run_id=run_id,
            commit=commit,
            expected_uid=os.geteuid(),
        )
        os.rename(
            staging_name,
            release_name,
            src_dir_fd=release_root_fd,
            dst_dir_fd=release_root_fd,
        )
        published = True
        os.fsync(release_root_fd)
        # Publish a single pending target without replacing any existing request.
        os.symlink(release_name, "pending", dir_fd=release_root_fd)
        os.fsync(release_root_fd)
        return release_root / release_name
    except (OSError, TrustError) as exc:
        raise InstallError("release preparation failed closed") from exc
    finally:
        if not published:
            try:
                shutil.rmtree(release_root / staging_name)
            except FileNotFoundError:
                pass
        if lock_fd >= 0:
            os.close(lock_fd)
        os.close(release_root_fd)


def main() -> int:
    try:
        if os.geteuid() != 0:
            raise InstallError("installer must run as root")
        account = pwd.getpwnam("paper-api-deploy")
        bundle = _read_incoming_bundle(INCOMING_DIR, expected_uid=account.pw_uid, expected_gid=account.pw_gid)
        release = prepare_release(
            bundle,
            trust_store=TRUST_STORE,
            replay_state=REPLAY_STATE,
            release_root=RELEASE_ROOT,
        )
        _audit("prepared", release.name.split("-", 1)[0])
        print("BACKEND_RELEASE_PREPARED", flush=True)
        return 0
    except (OSError, KeyError, InstallError, TrustError) as exc:
        _audit(type(exc).__name__)
        print("BACKEND_INSTALL_FAILED", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
