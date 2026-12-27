#!/usr/bin/env python3
"""Fail-closed, read-only SSH dispatcher for the VPS administration agent.

The SSH forced-command wrapper must execute this file with a clean environment.
Only exact operation identifiers are accepted; no shell or user arguments run.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import syslog

MAX_OUTPUT = 8_000
TIMEOUT_SECONDS = 8
SERVICES = ("binance-paper-api.service", "binance-altcoin-research.service", "caddy.service", "ssh.service")
JOURNAL_SERVICES = ("binance-paper-api.service", "binance-altcoin-research.service", "caddy.service")
DISK_PATHS = ("/", "/opt/binance-ai-trader-v2", "/var/www")
SECRET_PATTERNS = (
    re.compile(r"(?i)(bearer\\s+)[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)((?:api[_-]?key|secret|token|password)\\s*[=:]\\s*)[^\\s,;]+"),
    re.compile(r"(?i)(authorization\\s*:\\s*)[^\\r\\n]+"),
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
        stderr=subprocess.STDOUT,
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


def _redact(text: str) -> str:
    for pattern in SECRET_PATTERNS:
        text = pattern.sub(r"\\1[REDACTED]", text)
    return text[:MAX_OUTPUT] + ("\\n[OUTPUT TRUNCATED]" if len(text) > MAX_OUTPUT else "")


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


def journal_tail(service: str) -> str:
    if service not in JOURNAL_SERVICES:
        raise ValueError("service is not allowlisted for journal access")
    output = _run(("/usr/bin/journalctl", "--no-pager", "--output=short-iso", "--lines=50", "--unit", service))
    return json.dumps({"operation": "journal-tail", "service": service, "lines": _redact(output)}, ensure_ascii=False)


def dispatch(original_command: str) -> tuple[str, str]:
    # Exact grammar only. No whitespace trimming, shell parsing, or arbitrary arguments.
    if original_command == "health-summary":
        return "health-summary", health_summary()
    if original_command == "disk-check":
        return "disk-check", disk_check()
    if original_command == "service-status":
        return "service-status", service_status()
    prefix = "journal-tail:"
    if original_command.startswith(prefix):
        service = original_command[len(prefix):]
        if not service or ":" in service or " " in service:
            raise ValueError("invalid journal-tail argument")
        return "journal-tail", journal_tail(service)
    raise ValueError("operation is not allowlisted")


def main() -> int:
    original = os.environ.get("SSH_ORIGINAL_COMMAND", "")
    try:
        operation, output = dispatch(original)
        _audit(operation, "success")
        print(_redact(output))
        return 0
    except (ValueError, RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        _audit("rejected-or-failed", type(exc).__name__)
        print("VPS_ADMIN_OPERATION_FAILED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
