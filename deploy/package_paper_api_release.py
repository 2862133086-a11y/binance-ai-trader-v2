#!/usr/bin/env python3
"""Build a signed Paper API bundle from the exact static Python import closure."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from deploy.package_backend_release import build_bundle
from deploy.paper_api_import_closure import build_import_closure
from deploy.paper_api_release_policy import CLOSURE_PATH


def build_paper_api_bundle(
    root: Path, output: Path, commit: str, run_id: int, signing_key: Path,
) -> None:
    root = Path(root).resolve(strict=True)
    closure = build_import_closure(root)
    closure_path = root / CLOSURE_PATH
    if closure_path.parent.is_symlink():
        raise ValueError("release inventory directory must not be a symlink")
    closure_path.parent.mkdir(parents=True, exist_ok=True)
    if not closure_path.parent.is_dir():
        raise ValueError("release inventory directory is unavailable")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(closure_path, flags, 0o600)
    try:
        payload = json.dumps(
            closure, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        view = memoryview(payload)
        while view:
            count = os.write(fd, view)
            if count <= 0:
                raise OSError("short write while creating closure inventory")
            view = view[count:]
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        includes = [item["path"] for item in closure["files"]]
        includes.append(CLOSURE_PATH)
        build_bundle(
            root=root,
            output=output,
            commit=commit,
            run_id=run_id,
            signing_key=signing_key,
            includes=includes,
        )
    finally:
        closure_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--signing-key", type=Path, required=True)
    args = parser.parse_args()
    build_paper_api_bundle(
        args.root, args.output, args.commit, args.run_id, args.signing_key
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
