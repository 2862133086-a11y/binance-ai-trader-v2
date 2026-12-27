#!/usr/bin/env python3
"""Create a bounded, Ed25519-signed backend release bundle.

The builder is offline and verification-contract-only: it never deploys, extracts,
or contacts a server. Inputs are explicit --include paths beneath --root.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tarfile
import tempfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploy.backend_release_bundle import (
    CONTRACT,
    MAX_ARTIFACT,
    MAX_BUNDLE,
    MAX_FILES,
    MAX_FILE_BYTES,
    MAX_TOTAL_BYTES,
    canonical_json,
)

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".sqlite", ".db", ".pyc")
FORBIDDEN_PARTS = {".git", ".venv", "venv", "__pycache__", "node_modules"}


class BuildError(ValueError):
    """The requested release input is unsafe or exceeds contract limits."""


def _relative_path(value: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise BuildError("invalid include path")
    path = PurePosixPath(value)
    if path.is_absolute() or path.as_posix() != value or any(p in ("", ".", "..") for p in path.parts):
        raise BuildError("include paths must be canonical relative POSIX paths")
    if ":" in path.parts[0]:
        raise BuildError("drive-like include path")
    return path


def _collect_files(root: Path, includes: list[str]) -> list[tuple[str, Path, bytes]]:
    if not includes:
        raise BuildError("at least one --include path is required")
    root_info = os.lstat(root)
    if not stat.S_ISDIR(root_info.st_mode):
        raise BuildError("root must be a real directory")
    root = root.resolve(strict=True)
    collected: dict[str, tuple[Path, bytes]] = {}
    for raw in includes:
        relative = _relative_path(raw)
        candidate = root.joinpath(*relative.parts)
        try:
            info = os.lstat(candidate)
        except OSError as exc:
            raise BuildError(f"include path does not exist: {raw}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise BuildError("symlinks are not allowed in release inputs")
        paths = [candidate]
        if stat.S_ISDIR(info.st_mode):
            paths = []
            for current, dirs, files in os.walk(candidate, topdown=True, followlinks=False):
                current_path = Path(current)
                for name in list(dirs):
                    item = current_path / name
                    if item.is_symlink():
                        raise BuildError("symlinks are not allowed in release inputs")
                    if name in FORBIDDEN_PARTS:
                        dirs.remove(name)
                for name in files:
                    paths.append(current_path / name)
        elif not stat.S_ISREG(info.st_mode):
            raise BuildError("release inputs must be regular files or directories")
        for path in sorted(paths):
            if path.is_symlink() or not path.is_file():
                raise BuildError("symlinks and special files are not allowed")
            resolved = path.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise BuildError("release input escapes root")
            name = path.relative_to(root).as_posix()
            safe = _relative_path(name)
            lowered_parts = {part.lower() for part in safe.parts}
            if lowered_parts & FORBIDDEN_PARTS or any(part.lower().startswith(".env") for part in safe.parts):
                raise BuildError("secret or environment paths are forbidden")
            if safe.suffix.lower() in FORBIDDEN_SUFFIXES or safe.name.lower() in {".netrc", "id_rsa", "id_ed25519"}:
                raise BuildError("secret, database, or bytecode files are forbidden")
            if name in collected:
                raise BuildError("duplicate include path")
            file_info = os.lstat(path)
            if not stat.S_ISREG(file_info.st_mode):
                raise BuildError("release inputs must be regular files")
            if file_info.st_size < 0 or file_info.st_size > MAX_FILE_BYTES:
                raise BuildError("file size limit exceeded")
            data = path.read_bytes()
            if len(data) != file_info.st_size:
                raise BuildError("file changed while being read")
            collected[name] = (path, data)
            if len(collected) > MAX_FILES:
                raise BuildError("too many release files")
    if not collected:
        raise BuildError("release contains no files")
    total = sum(len(data) for _, data in collected.values())
    if total > MAX_TOTAL_BYTES:
        raise BuildError("release total size limit exceeded")
    return [(name, *collected[name]) for name in sorted(collected)]


def _load_signing_key(path: Path) -> Ed25519PrivateKey:
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise BuildError("signing key is unavailable") from exc
    if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
        raise BuildError("signing key must be a regular 0600 file")
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    except (ValueError, TypeError) as exc:
        raise BuildError("signing key must be an unencrypted PEM private key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise BuildError("signing key must be Ed25519")
    return key


def build_bundle(root: Path, output: Path, commit: str, run_id: int, signing_key: Path, includes: list[str]) -> None:
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise BuildError("invalid commit SHA")
    if isinstance(run_id, bool) or not isinstance(run_id, int) or run_id <= 0:
        raise BuildError("invalid workflow run ID")
    entries = _collect_files(root, includes)
    key = _load_signing_key(signing_key)

    artifact_buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=artifact_buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            directories = sorted({
                str(PurePosixPath(name).parent)
                for name, _, _ in entries
                if str(PurePosixPath(name).parent) != "."
            })
            for name in directories:
                info = tarfile.TarInfo(name + "/")
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = info.mtime = 0
                archive.addfile(info)
            for name, _, data in entries:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                info.mode = 0o644
                info.uid = info.gid = info.mtime = 0
                archive.addfile(info, io.BytesIO(data))
    artifact = artifact_buffer.getvalue()
    if len(artifact) > MAX_ARTIFACT:
        raise BuildError("compressed backend artifact exceeds limit")

    inventory = [
        {"path": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        for name, _, data in entries
    ]
    manifest = {
        "schema": CONTRACT,
        "commit": commit,
        "workflow_run_id": run_id,
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "file_count": len(inventory),
        "total_bytes": sum(item["size"] for item in inventory),
        "files": inventory,
    }
    manifest_bytes = canonical_json(manifest)
    signature = key.sign(manifest_bytes)

    output = Path(output)
    if output.exists() or output.is_symlink():
        raise BuildError("output already exists")
    if not output.parent.is_dir() or output.parent.is_symlink():
        raise BuildError("output parent must be an existing real directory")
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix=".backend-release-", delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        os.chmod(temp_path, 0o600)
        with temp_path.open("wb") as stream:
            with tarfile.open(fileobj=stream, mode="w", format=tarfile.USTAR_FORMAT) as archive:
                for name, data in (
                    ("manifest.json", manifest_bytes),
                    ("manifest.sig", signature),
                    ("backend.tar.gz", artifact),
                ):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o600
                    info.uid = info.gid = info.mtime = 0
                    archive.addfile(info, io.BytesIO(data))
        if temp_path.stat().st_size > MAX_BUNDLE:
            raise BuildError("release bundle exceeds limit")
        os.replace(temp_path, output)
    finally:
        temp_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--signing-key", type=Path, required=True)
    parser.add_argument("--include", action="append", default=[], help="root-relative file or directory; repeat as needed")
    args = parser.parse_args()
    build_bundle(args.root, args.output, args.commit, args.run_id, args.signing_key, args.include)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
