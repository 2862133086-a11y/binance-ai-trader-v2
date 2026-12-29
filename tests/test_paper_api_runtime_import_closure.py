"""Isolated import-only trace for the Paper API runtime.

This test imports the real server module in a child process. It deliberately
never calls server.main(), starts the Paper runtime, opens a listener, or
contacts an external service.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from deploy.paper_api_import_closure import build_import_closure


ROOT = Path(__file__).resolve().parents[1]


def test_real_server_imports_are_covered_by_static_python_closure():
    static_paths = {
        item["path"]
        for item in build_import_closure(ROOT)["files"]
    }
    probe = r"""
import json
from pathlib import Path
import socket
import sys
import urllib.request

def deny_network(*args, **kwargs):
    raise AssertionError("network access is forbidden during import tracing")

socket.socket.connect = deny_network
socket.create_connection = deny_network
urllib.request.urlopen = deny_network

import backend.api.server

root = Path.cwd().resolve()
loaded = set()
for module in tuple(sys.modules.values()):
    path = getattr(module, "__file__", None)
    if not path:
        continue
    try:
        relative = Path(path).resolve().relative_to(root).as_posix()
    except (OSError, ValueError):
        continue
    if relative.startswith("backend/") and relative.endswith(".py"):
        loaded.add(relative)
print(json.dumps(sorted(loaded)))
"""
    clean_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", str(ROOT)),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [sys.executable, "-B", "-c", probe],
        cwd=ROOT,
        env=clean_env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    runtime_paths = set(json.loads(result.stdout))
    missing = sorted(runtime_paths - static_paths)
    assert not missing, (
        "runtime import trace found backend modules missing from static "
        f"closure: {missing}"
    )
