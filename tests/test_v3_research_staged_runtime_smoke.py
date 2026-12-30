"""Exercise the exact V3 release file set from a staged import root.

This mirrors the installer's preflight layout: only allowlisted backend files
are present beneath a temporary import root, with no checkout on sys.path.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PACKAGER = ROOT / "deploy/package_binance_v3_research_release.py"


def _release_files() -> list[str]:
    tree = ast.parse(PACKAGER.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "FILES"
            for target in node.targets
        ):
            return ast.literal_eval(node.value)
    raise AssertionError("V3 release packager FILES allowlist was not found")


def test_exact_v3_release_files_import_runtime_from_staged_root(tmp_path):
    files = _release_files()
    stage_root = tmp_path / "staged-release"
    backend_root = stage_root / "backend"
    backend_root.mkdir(parents=True, mode=0o750)

    for relative in files:
        if not relative.startswith("backend/"):
            continue
        source = ROOT / relative
        assert source.is_file() and not source.is_symlink(), relative
        destination = stage_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o750)
        shutil.copyfile(source, destination)

    # Match the installer: a traversable stage root and service-readable
    # backend/package directories. No repository path is added to PYTHONPATH.
    stage_root.chmod(0o711)
    for directory in sorted(
        (path for path in backend_root.rglob("*") if path.is_dir()),
        key=lambda path: len(path.parts),
    ):
        directory.chmod(0o750)
    backend_root.chmod(0o750)

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(stage_root)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUNBUFFERED"] = "1"
    # pytest-cov exports these to child processes. Remove them so this
    # isolated import probe does not add every imported V3 module as
    # zero-coverage files to the parent test run's coverage threshold.
    for name in tuple(environment):
        if name.startswith(("COV_CORE_", "COVERAGE_")):
            environment.pop(name)

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "backend.market_data.binance_v3_research_runtime",
            "--help",
        ],
        cwd=stage_root,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, (
        "V3 staged runtime import/CLI preflight failed; "
        f"exit={result.returncode}; stderr={result.stderr[-2000:]}"
    )
    assert "--public-snapshot-output" in result.stdout
