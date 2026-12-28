#!/usr/bin/env python3
"""Fail-closed, read-only SSH dispatcher for the VPS administration agent.

The SSH forced-command wrapper must execute this file with a clean environment.
Only exact operation identifiers are accepted; no shell or user arguments run.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import syslog

MAX_OUTPUT = 8_000
TIMEOUT_SECONDS = 8
SERVICES = ("binance-paper-api.service", "binance-altcoin-research.service", "caddy.service", "ssh.service")
DISK_PATHS = ("/", "/opt/binance-ai-trader-v2", "/var/www")
# Exact metadata-only inventory. lstat() never follows symlinks and no file contents are read.
PATH_METADATA_TARGETS = (
    "/opt",
    "/opt/binance-ai-trader-v2",
    "/opt/binance-ai-trader-v2/frontend",
    "/opt/binance-ai-trader-v2/frontend/dist",
    "/opt/binance-ai-trader-v2/backend",
    "/opt/binance-ai-trader-v2/backend/api",
    "/opt/binance-ai-trader-v2/backend/api/app.py",
    "/opt/binance-ai-trader-v2/backend/api/server.py",
    "/opt/binance-ai-trader-v2/.venv",
    "/opt/binance-ai-trader-v2/.venv/bin/python",
    "/etc/binance-ai-trader",
    "/etc/binance-ai-trader/paper-runtime.env",
    "/etc/systemd/system/binance-paper-api.service",
    "/var/www",
    "/var/www/binance-trader",
    "/var/www/binance-console",
    "/var/lib/binance-console",
    "/srv",
    "/etc/caddy",
    "/etc/caddy/Caddyfile",
)


def _audit(operation: str, result: str) -> None:
    # Never include command output, environment values, or credentials in audit logs.
    syslog.openlog(ident="vps-admin-agent", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation={operation} result={result}")


def _run(argv: tuple[str, ...]) -> str:
    completed = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_SECONDS,
        check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"},
    )
    if completed.returncode != 0:
        raise RuntimeError(f"fixed command failed (exit={completed.returncode})")
    return completed.stdout


def _limit_output(text: str) -> str:
    return text[:MAX_OUTPUT] + ("\n[OUTPUT TRUNCATED]" if len(text) > MAX_OUTPUT else "")


def health_summary() -> str:
    statuses = {}
    for service in SERVICES:
        result = subprocess.run(
            ("/usr/bin/systemctl", "is-active", service),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
        )
        statuses[service] = result.stdout.strip() if result.returncode in (0, 3) else "unknown"
    return json.dumps({"operation": "health-summary", "services": statuses}, ensure_ascii=False)


def disk_check() -> str:
    rows = []
    for path in DISK_PATHS:
        usage = shutil.disk_usage(path)
        rows.append({
            "path": path,
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "used_percent": round(usage.used / usage.total * 100, 1) if usage.total else 0,
        })
    return json.dumps({"operation": "disk-check", "filesystems": rows}, ensure_ascii=False)


def service_status() -> str:
    rows = []
    for service in SERVICES:
        rows.append({"service": service, "status": _run(("/usr/bin/systemctl", "show", "--no-pager", "--property=Id,ActiveState,SubState,UnitFileState", service))})
    return json.dumps({"operation": "service-status", "services": rows}, ensure_ascii=False)


def path_metadata() -> str:
    rows = []
    for path in PATH_METADATA_TARGETS:
        try:
            info = os.lstat(path)
            mode = stat.S_IMODE(info.st_mode)
            if stat.S_ISDIR(info.st_mode):
                kind = "directory"
            elif stat.S_ISREG(info.st_mode):
                kind = "regular-file"
            elif stat.S_ISLNK(info.st_mode):
                kind = "symlink"
            else:
                kind = "other"
            rows.append({
                "path": path,
                "exists": True,
                "kind": kind,
                "mode": format(mode, "04o"),
                "uid": info.st_uid,
                "gid": info.st_gid,
            })
        except FileNotFoundError:
            rows.append({"path": path, "exists": False})
        except OSError as exc:
            rows.append({"path": path, "exists": None, "error": type(exc).__name__})
    return json.dumps({"operation": "path-metadata", "paths": rows}, ensure_ascii=False)


def console_release_status() -> str:
    """Report active signed static release metadata without reading file contents."""
    root = "/var/www/binance-console"
    releases_root = os.path.join(root, "releases")
    current = os.path.join(root, "current")
    lock_path = "/var/lib/binance-console/install.lock"

    def metadata(path: str, expected_kind: str | None = None) -> dict:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return {"path": path, "exists": False}
        except OSError as exc:
            return {"path": path, "exists": None, "error": type(exc).__name__}
        if stat.S_ISDIR(info.st_mode):
            kind = "directory"
        elif stat.S_ISREG(info.st_mode):
            kind = "regular-file"
        elif stat.S_ISLNK(info.st_mode):
            kind = "symlink"
        else:
            kind = "other"
        result = {
            "path": path,
            "exists": True,
            "kind": kind,
            "mode": format(stat.S_IMODE(info.st_mode), "04o"),
            "uid": info.st_uid,
            "gid": info.st_gid,
        }
        if expected_kind is not None:
            result["expected_kind"] = expected_kind
            result["matches_expected_kind"] = kind == expected_kind
        return result

    root_meta = metadata(root, "directory")
    state_root_meta = metadata("/var/lib/binance-console", "directory")
    result = {
        "operation": "console-release-status",
        "root": root_meta,
        "state_directory": state_root_meta,
        "releases_directory": None,
        "current": None,
        "active_release_target": None,
        "active_release": None,
        "static_files": [],
        "deploy_lock": None,
    }
    if root_meta.get("kind") != "directory":
        result["active_release_error"] = "console-root-not-real-directory"
        return json.dumps(result, ensure_ascii=False)
    result["releases_directory"] = metadata(releases_root, "directory")
    result["current"] = metadata(current, "symlink")
    if state_root_meta.get("kind") == "directory":
        result["deploy_lock"] = metadata(lock_path, "regular-file")
    else:
        result["deploy_lock"] = {"path": lock_path, "exists": None, "error": "state-directory-not-real-directory"}

    # Never follow an untrusted current pointer. Accept only the installer's exact
    # relative release-name grammar, then lstat each fixed child path.
    if not current_meta.get("exists") or current_meta.get("kind") != "symlink":
        return json.dumps(result, ensure_ascii=False)
    try:
        target = os.readlink(current)
    except OSError as exc:
        result["current_readlink_error"] = type(exc).__name__
        return json.dumps(result, ensure_ascii=False)
    result["active_release_target"] = target
    match = re.fullmatch(r"releases/([0-9a-f]{40}-[0-9]+)", target)
    if match is None:
        result["active_release_error"] = "target-not-allowlisted"
        return json.dumps(result, ensure_ascii=False)
    if releases_meta.get("kind") != "directory":
        result["active_release_error"] = "releases-directory-not-real-directory"
        return json.dumps(result, ensure_ascii=False)

    release_id = match.group(1)
    release_path = os.path.join(releases_root, release_id)
    release_meta = metadata(release_path, "directory")
    result["active_release"] = release_meta
    if release_meta.get("kind") != "directory":
        result["active_release_error"] = "release-not-real-directory"
        return json.dumps(result, ensure_ascii=False)

    for filename in ("index.html", "app.js", "styles.css"):
        result["static_files"].append(metadata(os.path.join(release_path, filename), "regular-file"))
    return json.dumps(result, ensure_ascii=False)


def caddy_info() -> str:
    """Return only fixed Caddy binary version and systemd identity metadata."""
    version = _run(("/usr/bin/caddy", "version")).strip()
    unit = _run((
        "/usr/bin/systemctl", "show", "--no-pager",
        "--property=Id,ActiveState,SubState,User,Group", "caddy.service",
    )).strip()
    return json.dumps({
        "operation": "caddy-info",
        "version": version,
        "systemd": unit,
        "identity_note": "Empty User/Group means systemd defaults apply.",
    }, ensure_ascii=False)


def backend_info() -> str:
    """Return fixed Paper API unit metadata and filesystem metadata only."""
    unit = _run((
        "/usr/bin/systemctl", "show", "--no-pager",
        "--property=Id,ActiveState,SubState,User,Group,WorkingDirectory,ExecStart,EnvironmentFiles,FragmentPath",
        "binance-paper-api.service",
    )).strip()
    paths = json.loads(path_metadata())["paths"]
    return json.dumps({
        "operation": "backend-info",
        "systemd": unit,
        "paths": paths,
        "note": "Environment file contents and process environment are never read.",
    }, ensure_ascii=False)



def backend_runtime_security() -> str:
    """Probe only the loopback Paper API and report listener/CSRF status codes."""
    listener_text = _run(("/usr/bin/ss", "-H", "-ltn", "sport", "=", ":8000")).strip()
    listeners = []
    for line in listener_text.splitlines():
        fields = line.split()
        if len(fields) >= 4:
            listeners.append(fields[3])
    loopback_only = bool(listeners) and all(
        endpoint.startswith("127.") or endpoint.startswith("[::1]:") or endpoint.startswith("::1:")
        for endpoint in listeners
    )

    health_status = None
    csrf_valid_origin_status = None
    csrf_invalid_origin_status = None
    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=3)
    try:
        connection.request("GET", "/healthz", headers={"Host": "paperharbor.duckdns.org"})
        response = connection.getresponse()
        health_status = response.status
        response.read(0)
    except OSError:
        pass
    finally:
        connection.close()

    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=3)
    try:
        connection.request(
            "POST", "/__vps_admin_csrf_probe__",
            body=b"x",
            headers={
                "Host": "paperharbor.duckdns.org",
                "Origin": "https://paperharbor.duckdns.org",
                "Content-Type": "text/plain",
            },
        )
        response = connection.getresponse()
        csrf_valid_origin_status = response.status
        response.read(0)
    except OSError:
        pass
    finally:
        connection.close()

    connection = http.client.HTTPConnection("127.0.0.1", 8000, timeout=3)
    try:
        connection.request(
            "POST", "/__vps_admin_csrf_probe__",
            body=b"{}",
            headers={
                "Host": "paperharbor.duckdns.org",
                "Origin": "https://invalid.example",
                "Content-Type": "application/json",
            },
        )
        response = connection.getresponse()
        csrf_invalid_origin_status = response.status
        response.read(0)
    except OSError:
        pass
    finally:
        connection.close()

    return json.dumps({
        "operation": "backend-runtime-security",
        "listeners_8000": listeners,
        "loopback_only": loopback_only,
        "healthz_status": health_status,
        "csrf_valid_origin_wrong_content_type_status": csrf_valid_origin_status,
        "csrf_invalid_origin_status": csrf_invalid_origin_status,
        "csrf_probe_expected_statuses": {"healthz": 200, "valid_origin_wrong_content_type": 415, "invalid_origin": 403},
        "note": "POST probes target a fixed nonexistent path; response bodies and environment variables are never read.",
    }, ensure_ascii=False)


def dispatch(original_command: str) -> tuple[str, str]:
    # Exact grammar only. No whitespace trimming, shell parsing, or arbitrary arguments.
    if original_command == "health-summary":
        return "health-summary", health_summary()
    if original_command == "disk-check":
        return "disk-check", disk_check()
    if original_command == "service-status":
        return "service-status", service_status()
    if original_command == "path-metadata":
        return "path-metadata", path_metadata()
    if original_command == "console-release-status":
        return "console-release-status", console_release_status()
    if original_command == "caddy-info":
        return "caddy-info", caddy_info()
    if original_command == "backend-info":
        return "backend-info", backend_info()
    if original_command == "backend-runtime-security":
        return "backend-runtime-security", backend_runtime_security()
    raise ValueError("operation is not allowlisted")


def main() -> int:
    original = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        operation, output = dispatch(original)
        _audit(operation, "success")
        print(_limit_output(output))
        return 0
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        _audit("rejected-or-failed", type(exc).__name__)
        print("VPS_ADMIN_OPERATION_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
