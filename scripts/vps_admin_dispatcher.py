#!/usr/bin/env python3
"""Fail-closed, read-only SSH dispatcher for the VPS administration agent.

The SSH forced-command wrapper must execute this file with a clean environment.
Only exact operation identifiers are accepted; no shell or user arguments run.
"""
from __future__ import annotations

import http.client
from datetime import datetime, timezone
import json
import os
import shutil
import stat
import subprocess
import sys
import syslog

MAX_OUTPUT = 8_000
TIMEOUT_SECONDS = 8
MAX_SNAPSHOT_BYTES = 256 * 1024
RESEARCH_SNAPSHOT_PATH = "/var/www/paperharbor/research/altcoin-research.json"
RESEARCH_STALE_AFTER_SECONDS = 15 * 60
SERVICES = ("binance-paper-api.service", "binance-altcoin-research.service", "binance-v3-research.service", "binance-v3-research-install-worker.service", "binance-v3-research-install.path", "caddy.service", "ssh.service")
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
    "/etc/binance-v3-research.env",
    "/etc/binance-v3-research-deploy",
    "/etc/binance-v3-research-deploy/release-ed25519.pub",
    "/etc/systemd/system/binance-v3-research.service",
    "/etc/systemd/system/binance-v3-research-install-worker.service",
    "/etc/systemd/system/binance-v3-research-install.path",
    "/opt/binance-v3-research",
    "/opt/binance-v3-research/backend",
    "/var/lib/binance-v3-research",
    "/var/lib/binance-v3-deploy",
    "/var/lib/binance-v3-deploy/incoming",
    "/var/lib/binance-v3-deploy/status",
    "/usr/local/libexec/binance_v3_research_receiver.py",
    "/usr/local/libexec/binance_v3_research_install_worker.py",
    "/usr/local/sbin/binance-v3-research-install",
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



def research_snapshot_diagnostics() -> str:
    """Return only fixed aggregate fields from the public research snapshot."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(RESEARCH_SNAPSHOT_PATH, flags)
    except FileNotFoundError:
        return json.dumps({"operation": "research-snapshot-diagnostics", "status": "missing", "diagnostics": None})
    except OSError:
        return json.dumps({"operation": "research-snapshot-diagnostics", "status": "unreadable", "diagnostics": None})
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SNAPSHOT_BYTES:
            return json.dumps({"operation": "research-snapshot-diagnostics", "status": "invalid_file", "diagnostics": None})
        chunks = []
        remaining = MAX_SNAPSHOT_BYTES + 1
        while remaining > 0:
            chunk = os.read(descriptor, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return json.dumps({"operation": "research-snapshot-diagnostics", "status": "oversized", "diagnostics": None})
    finally:
        os.close(descriptor)
    try:
        snapshot = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return json.dumps({"operation": "research-snapshot-diagnostics", "status": "invalid_json", "diagnostics": None})
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("diagnostics"), dict):
        return json.dumps({"operation": "research-snapshot-diagnostics", "status": "missing_diagnostics", "diagnostics": None})
    source = snapshot["diagnostics"]
    def counter(value):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return min(value, 1_000_000)
    def counter_map(value, keys):
        if not isinstance(value, dict):
            return None
        return {key: counter(value.get(key)) for key in keys}
    def finite_number(value, minimum=0.0, maximum=100.0):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if not __import__("math").isfinite(value) or value < minimum or value > maximum:
            return None
        return round(float(value), 2)
    def score_distribution(value):
        if not isinstance(value, dict):
            return None
        return {
            "count": counter(value.get("count")),
            "mean": finite_number(value.get("mean")),
            "median": finite_number(value.get("median")),
            "min": finite_number(value.get("min")),
            "max": finite_number(value.get("max")),
            "buckets": counter_map(
                value.get("buckets"),
                ("0_19", "20_39", "40_59", "60_79", "80_100"),
            ),
        }
    component_weights = {
        "volume_anomaly": 14,
        "price_relative_strength": 10,
        "open_interest_change": 12,
        "taker_flow": 13,
        "order_book_depth_spread": 10,
        "volatility_breakout": 12,
        "ma_deviation": 10,
        "three_day_quote_volume_expansion": 19,
    }
    def component_stats(value):
        if not isinstance(value, dict):
            return None
        output = {}
        for key, weight in component_weights.items():
            item = value.get(key)
            if not isinstance(item, dict):
                output[key] = None
                continue
            output[key] = {
                "weight": weight,
                "count": counter(item.get("count")),
                "mean": finite_number(item.get("mean"), 0, weight),
                "mean_percent_of_weight": finite_number(item.get("mean_percent_of_weight")),
                "min": finite_number(item.get("min"), 0, weight),
                "max": finite_number(item.get("max"), 0, weight),
                "zero_score_count": counter(item.get("zero_score_count")),
                "full_score_count": counter(item.get("full_score_count")),
            }
        return output
    diagnostics = {
        "source_result_count": counter(source.get("source_result_count")),
        "v2_result_count": counter(source.get("v2_result_count")),
        "scored_count": counter(source.get("scored_count")),
        "ranking_eligible_count": counter(source.get("ranking_eligible_count")),
        "status_counts": counter_map(source.get("status_counts"), ("success", "incomplete", "stale_data", "invalid_data", "other")),
        "overall_grade_counts": counter_map(source.get("overall_grade_counts"), ("S", "A", "B", "C", "D")),
        "data_quality_grade_counts": counter_map(source.get("data_quality_grade_counts"), ("A", "B", "C", "D")),
        "three_day_quote_volume_status_counts": counter_map(source.get("three_day_quote_volume_status_counts"), ("success", "incomplete", "missing")),
        "raw_score_distribution": score_distribution(source.get("raw_score_distribution")),
        "final_score_distribution": score_distribution(source.get("final_score_distribution")),
        "score_component_stats": component_stats(source.get("score_component_stats")),
        "direction_counts": counter_map(source.get("direction_counts"), ("up", "down", "neutral", "unknown")),
        "full_scan_alert_count": counter(source.get("full_scan_alert_count")),
    }
    def parse_timestamp(value):
        if not isinstance(value, str) or len(value) > 64:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.astimezone(timezone.utc) if parsed.tzinfo is not None else None
    scanned_at = parse_timestamp(snapshot.get("scanned_at"))
    published_at = parse_timestamp(snapshot.get("published_at"))
    reference_time = scanned_at or published_at
    age_seconds = max(0, round((datetime.now(timezone.utc) - reference_time).total_seconds(), 1)) if reference_time else None
    def total(mapping):
        if not isinstance(mapping, dict) or any(value is None for value in mapping.values()):
            return None
        return sum(mapping.values())
    source_count = diagnostics["source_result_count"]
    v2_count = diagnostics["v2_result_count"]
    scored_count = diagnostics["scored_count"]
    eligible_count = diagnostics["ranking_eligible_count"]
    status_total = total(diagnostics["status_counts"])
    quote_total = total(diagnostics["three_day_quote_volume_status_counts"])
    grade_total = total(diagnostics["overall_grade_counts"])
    quality_total = total(diagnostics["data_quality_grade_counts"])
    raw_distribution = diagnostics["raw_score_distribution"]
    final_distribution = diagnostics["final_score_distribution"]
    raw_score_count = raw_distribution.get("count") if isinstance(raw_distribution, dict) else None
    final_score_count = final_distribution.get("count") if isinstance(final_distribution, dict) else None
    direction_total = total(diagnostics["direction_counts"])
    alert_count = diagnostics["full_scan_alert_count"]
    component_counts = [
        item.get("count") for item in (diagnostics["score_component_stats"] or {}).values()
        if isinstance(item, dict)
    ]
    checks = {
        "v2_not_above_source": v2_count <= source_count if v2_count is not None and source_count is not None else None,
        "scored_not_above_v2": scored_count <= v2_count if scored_count is not None and v2_count is not None else None,
        "eligible_not_above_scored": eligible_count <= scored_count if eligible_count is not None and scored_count is not None else None,
        "status_counts_match_v2": status_total == v2_count if status_total is not None and v2_count is not None else None,
        "quote_volume_counts_match_v2": quote_total == v2_count if quote_total is not None and v2_count is not None else None,
        "grade_counts_not_above_v2": grade_total <= v2_count if grade_total is not None and v2_count is not None else None,
        "quality_counts_not_above_v2": quality_total <= v2_count if quality_total is not None and v2_count is not None else None,
        "raw_score_count_not_above_scored": raw_score_count <= scored_count if raw_score_count is not None and scored_count is not None else None,
        "final_score_count_not_above_scored": final_score_count <= scored_count if final_score_count is not None and scored_count is not None else None,
        "direction_counts_match_v2": direction_total == v2_count if direction_total is not None and v2_count is not None else None,
        "alert_count_not_above_source": alert_count <= source_count if alert_count is not None and source_count is not None else None,
        "component_counts_not_above_scored": all(
            value is not None and scored_count is not None and value <= scored_count
            for value in component_counts
        ) if component_counts else None,
    }
    results = snapshot.get("results")
    displayed_count = len(results) if isinstance(results, list) else None
    output = {
        "operation": "research-snapshot-diagnostics",
        "status": "success",
        "scanned_at": scanned_at.isoformat() if scanned_at else None,
        "published_at": published_at.isoformat() if published_at else None,
        "snapshot_age_seconds": age_seconds,
        "is_stale": age_seconds > RESEARCH_STALE_AFTER_SECONDS if age_seconds is not None else None,
        "displayed_result_count": displayed_count,
        "diagnostics": diagnostics,
        "consistency_checks": checks,
        "research_only": snapshot.get("research_only") is True,
        "trading_enabled": snapshot.get("trading_enabled") is True,
    }
    return json.dumps(output, ensure_ascii=False, allow_nan=False)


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
    if original_command == "caddy-info":
        return "caddy-info", caddy_info()
    if original_command == "backend-info":
        return "backend-info", backend_info()
    if original_command == "backend-runtime-security":
        return "backend-runtime-security", backend_runtime_security()
    if original_command == "research-snapshot-diagnostics":
        return "research-snapshot-diagnostics", research_snapshot_diagnostics()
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
