#!/usr/bin/env python3
"""Package frontend/dist into a signed, bounded console release bundle."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

MAX_FILES = 10_000
MAX_BYTES = 256 * 1024 * 1024
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def package(dist: Path, output: Path, commit_sha: str, run_id: int, signing_key: Path) -> None:
    if not COMMIT_RE.fullmatch(commit_sha) or run_id <= 0:
        raise ValueError("invalid build identity")
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError("dist must be a real directory")
    key_info = signing_key.lstat()
    if not signing_key.is_file() or signing_key.is_symlink() or (key_info.st_mode & 0o777) != 0o600:
        raise ValueError("signing key must be a regular 0600 file")
    files = []
    total = 0
    for path in sorted(dist.rglob("*")):
        relative = path.relative_to(dist).as_posix()
        if path.is_symlink():
            raise ValueError("symlinks are not allowed in frontend/dist")
        if path.is_dir():
            continue
        if not path.is_file():
            raise ValueError("special files are not allowed")
        if relative.startswith("/") or any(part in ("", ".", "..") for part in PurePosixPath(relative).parts):
            raise ValueError("unsafe artifact path")
        lower = relative.lower()
        if lower.endswith((".map", ".pem", ".key")) or any(part.startswith(".env") for part in PurePosixPath(relative).parts):
            raise ValueError("source maps and secret-like files are not allowed")
        size = path.stat().st_size
        total += size
        files.append((relative, path, size))
    if not files or len(files) > MAX_FILES or total > MAX_BYTES:
        raise ValueError("artifact exceeds file or byte limits")
    if not any(name == "index.html" for name, _, _ in files):
        raise ValueError("frontend/dist/index.html is required")

    artifact_buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=artifact_buffer, mode="wb", mtime=0) as compressed:
        with tarfile.open(fileobj=compressed, mode="w") as archive:
            directories = sorted({str(PurePosixPath(name).parent) for name, _, _ in files if str(PurePosixPath(name).parent) != "."})
            for name in directories:
                info = tarfile.TarInfo(name + "/")
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                info.uid = info.gid = 0
                info.mtime = 0
                archive.addfile(info)
            for name, path, size in files:
                info = tarfile.TarInfo(name)
                info.size = size
                info.mode = 0o644
                info.uid = info.gid = 0
                info.mtime = 0
                with path.open("rb") as stream:
                    archive.addfile(info, stream)
    artifact = artifact_buffer.getvalue()
    if len(artifact) > 60 * 1024 * 1024:
        raise ValueError("compressed frontend artifact exceeds the transfer limit")
    manifest = {
        "artifact_sha256": hashlib.sha256(artifact).hexdigest(),
        "build_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit_sha": commit_sha,
        "file_count": len(files),
        "run_id": run_id,
        "total_bytes": total,
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    manifest_path = output.with_suffix(".manifest.json")
    signature_path = output.with_suffix(".manifest.sig")
    manifest_path.write_bytes(manifest_bytes)
    try:
        subprocess.run(
            ["/usr/bin/openssl", "pkeyutl", "-sign", "-inkey", str(signing_key),
             "-rawin", "-in", str(manifest_path), "-out", str(signature_path)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=10, check=True, env={"PATH": "/usr/bin:/bin", "LANG": "C"},
        )
        with output.open("wb") as stream:
            with tarfile.open(fileobj=stream, mode="w") as bundle:
                for name, data in (
                    ("manifest.json", manifest_bytes),
                    ("manifest.sig", signature_path.read_bytes()),
                    ("dist.tar.gz", artifact),
                ):
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o600
                    info.uid = info.gid = 0
                    info.mtime = 0
                    bundle.addfile(info, io.BytesIO(data))
        if output.stat().st_size > 64 * 1024 * 1024:
            output.unlink(missing_ok=True)
            raise ValueError("release bundle exceeds the transfer limit")
    finally:
        manifest_path.unlink(missing_ok=True)
        signature_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--signing-key", type=Path, required=True)
    args = parser.parse_args()
    package(args.dist, args.output, args.commit, args.run_id, args.signing_key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
