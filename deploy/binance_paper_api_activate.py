#!/usr/bin/env python3
"""Fixed root-only Paper API activation with health-gated rollback."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request

from deploy.backend_release_activation import ActivationError, activate_release

RELEASE_ROOT = Path("/opt/binance-backend/releases")
SERVICE = "binance-paper-api.service"
HEALTH_URL = "http://127.0.0.1:8000/healthz"
_RELEASE_NAME = re.compile(r"^[a-f0-9]{40}-[1-9][0-9]{0,18}$")


def _pending_release() -> str:
    if not os.path.islink(RELEASE_ROOT / "pending"):
        raise ActivationError("pending release marker must be a symlink")
    target = os.readlink(RELEASE_ROOT / "pending")
    if not _RELEASE_NAME.fullmatch(target):
        raise ActivationError("pending release marker is invalid")
    return target


def _systemd_property(name: str) -> str | None:
    if name not in {"WorkingDirectory", "User", "Group", "ExecStart", "EnvironmentFiles"}:
        raise ValueError("unsupported systemd property")
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", "show", f"--property={name}", "--value", SERVICE],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _unit_contract_valid() -> bool:
    working_directory = _systemd_property("WorkingDirectory")
    user = _systemd_property("User")
    group = _systemd_property("Group")
    exec_start = _systemd_property("ExecStart")
    environment_files = _systemd_property("EnvironmentFiles")
    return (
        working_directory == str(RELEASE_ROOT / "current")
        and user == "binance-trader"
        and group == "binance-trader"
        and exec_start is not None
        and "/opt/binance-ai-trader-v2/.venv/bin/python" in exec_start
        and "-m backend.api.server" in exec_start
        and environment_files is not None
        and "/etc/binance-ai-trader/paper-runtime.env" in environment_files
        and "/etc/binance-ai-trader/auth.env" in environment_files
    )


def _systemctl(*args: str) -> bool:
    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=45,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _auth_contract_valid() -> bool:
    headers = {"Host": "paperharbor.duckdns.org", "Accept": "application/json"}
    try:
        session_request = urllib.request.Request(
            "http://127.0.0.1:8000/api/v1/auth/session",
            headers=headers,
        )
        with urllib.request.urlopen(session_request, timeout=3) as response:
            if response.status != 200:
                return False
            session = json.loads(response.read(4096).decode("utf-8"))
    except (OSError, urllib.error.URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if session != {"authenticated": False}:
        return False

    invalid_origin = urllib.request.Request(
        "http://127.0.0.1:8000/api/v1/auth/login",
        data=b'{"password":"paper-api-health-probe"}',
        headers={
            **headers,
            "Origin": "https://invalid.example",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    valid_origin_bad_type = urllib.request.Request(
        "http://127.0.0.1:8000/api/v1/auth/login",
        data=b"x",
        headers={
            **headers,
            "Origin": "https://paperharbor.duckdns.org",
            "Sec-Fetch-Site": "same-origin",
            "Content-Type": "text/plain",
        },
        method="POST",
    )

    def status(request) -> int | None:
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status
        except urllib.error.HTTPError as error:
            return error.code
        except (OSError, urllib.error.URLError, TimeoutError):
            return None

    return status(invalid_origin) == 403 and status(valid_origin_bad_type) == 415


def _restart_and_check(release_name: str | None, *, require_auth: bool = True) -> bool:
    if release_name is None:
        if not _systemctl("stop", SERVICE):
            return False
        return not _systemctl("is-active", "--quiet", SERVICE)
    if not _systemctl("restart", SERVICE):
        return False
    request = urllib.request.Request(
        HEALTH_URL,
        headers={"Host": "paperharbor.duckdns.org", "Accept": "application/json"},
    )
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                if response.status == 200:
                    payload = json.loads(response.read(4096).decode("utf-8"))
                    if payload == {"status": "ok", "mode": "paper_only"}:
                        return not require_auth or _auth_contract_valid()
        except (OSError, urllib.error.URLError, TimeoutError, UnicodeDecodeError, json.JSONDecodeError):
            pass
        time.sleep(1)
    return False


def _remove_pending(expected: str) -> None:
    pending = RELEASE_ROOT / "pending"
    if not pending.is_symlink() or os.readlink(pending) != expected:
        raise ActivationError("pending release marker changed unexpectedly")
    pending.unlink()
    directory_fd = os.open(RELEASE_ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def main() -> int:
    if os.geteuid() != 0:
        print("PAPER_API_ACTIVATION_REJECTED", flush=True)
        return 1
    target = None
    try:
        if not _unit_contract_valid():
            raise ActivationError("effective systemd unit does not match the Paper API release contract")
        target = _pending_release()
        current = RELEASE_ROOT / "current"
        if not current.is_symlink():
            raise ActivationError("a verified rollback baseline is required before activation")
        previous = os.readlink(current)
        if not _RELEASE_NAME.fullmatch(previous):
            raise ActivationError("current rollback baseline is invalid")
        def restart_and_check(release_name: str | None) -> bool:
            # The previous baseline intentionally predates Owner Auth; rollback
            # must prove service health/Paper-only mode, not require new auth routes.
            return _restart_and_check(
                release_name,
                require_auth=release_name == target,
            )

        result = activate_release(
            RELEASE_ROOT,
            target,
            restart_and_check=restart_and_check,
        )
        _remove_pending(target)
        if result.healthy and not result.rolled_back:
            print("PAPER_API_ACTIVATED", flush=True)
            return 0
        print("PAPER_API_ROLLED_BACK", flush=True)
        return 1
    except (OSError, ActivationError):
        # Do not print exception strings or filesystem paths to the SSH caller.
        print("PAPER_API_ACTIVATION_FAILED", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
