#!/usr/bin/env python3
"""Package only the allowlisted static files from research-console/."""
from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import stat
import tempfile

from deploy.package_console_release import package

STATIC_FILES = ("index.html", "app.js", "styles.css")


def package_research_console(source: Path, output: Path, commit_sha: str, run_id: int, signing_key: Path) -> None:
    if source.is_symlink() or not source.is_dir():
        raise ValueError("research-console source must be a real directory")
    for path in source.rglob("*"):
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
            raise ValueError("research-console tree contains a symlink or special file")
        if stat.S_ISREG(info.st_mode):
            lower = path.name.lower()
            if lower.endswith((".map", ".pem", ".key")) or lower.startswith(".env"):
                raise ValueError("research-console tree contains a source map or secret-like file")

    with tempfile.TemporaryDirectory(prefix="research-console-release-") as temp:
        staged = Path(temp) / "static"
        staged.mkdir(mode=0o700)
        for filename in STATIC_FILES:
            source_file = source / filename
            info = source_file.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                raise ValueError(f"required static file is missing or unsafe: {filename}")
            shutil.copyfile(source_file, staged / filename)
        package(staged, output, commit_sha, run_id, signing_key)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=Path("research-console"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--signing-key", type=Path, required=True)
    args = parser.parse_args()
    package_research_console(args.source, args.output, args.commit, args.run_id, args.signing_key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
