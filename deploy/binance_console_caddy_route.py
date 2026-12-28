#!/usr/bin/env python3
"""Root-only, fail-closed updater for the single PaperHarbor /console/ Caddy route."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import fcntl
import re
import shutil
import stat
import subprocess
import syslog
import tempfile

CONFIG = Path("/etc/caddy/Caddyfile")
DOMAIN = "paperharbor.duckdns.org"
ROOT = "/var/www/binance-console/current"
BEGIN = "# BEGIN MANAGED BINANCE CONSOLE ROUTE"
END = "# END MANAGED BINANCE CONSOLE ROUTE"
BACKUP_PREFIX = "Caddyfile.pre-console-route."
LOCK_PATH = Path("/run/binance-console-caddy-route.lock")
ROUTE = (
    "\t" + BEGIN + "\n"
    "\t@consoleRoot path /console\n"
    "\tredir @consoleRoot /console/ 308\n"
    "\thandle_path /console/* {\n"
    "\t\troot * " + ROOT + "\n"
    "\t\ttry_files {path} /index.html\n"
    "\t\tfile_server\n"
    "\t}\n"
    "\t" + END + "\n"
)


class RouteUpdateError(RuntimeError):
    pass


def _audit(result: str) -> None:
    syslog.openlog(ident="binance-console-caddy-route", logoption=syslog.LOG_PID, facility=syslog.LOG_AUTHPRIV)
    syslog.syslog(syslog.LOG_INFO, f"operation=update-console-caddy-route result={result}")


def _matching_brace(text: str, opening: int) -> int:
    depth = 0
    quoted = False
    escaped = False
    comment = False
    for index in range(opening, len(text)):
        char = text[index]
        if comment:
            if char == "\n":
                comment = False
            continue
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "#":
            comment = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
            if depth < 0:
                break
    raise RouteUpdateError("Caddy site block braces are unbalanced")


def _site_bounds(text: str) -> tuple[int, int, int]:
    pattern = re.compile(r"(?m)^[ \t]*" + re.escape(DOMAIN) + r"[ \t]*\{[ \t]*$")
    matches = list(pattern.finditer(text))
    mentions = [line for line in text.splitlines() if DOMAIN in line]
    if len(matches) != 1 or len(mentions) != 1:
        raise RouteUpdateError("expected exactly one unambiguous PaperHarbor site address")
    opening = text.find("{", matches[0].start(), matches[0].end())
    closing = _matching_brace(text, opening)
    return matches[0].start(), opening, closing


def _line_bounds(text: str, start: int, end: int) -> list[tuple[int, int, str]]:
    result = []
    cursor = start
    while cursor < end:
        line_end = text.find("\n", cursor, end)
        if line_end < 0:
            line_end = end
        else:
            line_end += 1
        result.append((cursor, line_end, text[cursor:line_end].rstrip("\r\n")))
        cursor = line_end
    return result


def _route_region(site_text: str) -> tuple[int, int] | None:
    lines = _line_bounds(site_text, 0, len(site_text))
    begin_hits = [i for i, (_, _, line) in enumerate(lines) if line.strip() == BEGIN]
    end_hits = [i for i, (_, _, line) in enumerate(lines) if line.strip() == END]
    if begin_hits or end_hits:
        if len(begin_hits) != 1 or len(end_hits) != 1 or begin_hits[0] >= end_hits[0]:
            raise RouteUpdateError("managed console route markers are incomplete or duplicated")
        start = lines[begin_hits[0]][0]
        finish = lines[end_hits[0]][1]
        managed = site_text[start:finish]
        required = ("@consoleRoot path /console", "redir @consoleRoot /console/ 308",
                    "handle_path /console/*", "root * " + ROOT,
                    "try_files {path} /index.html", "file_server")
        if any(item not in managed for item in required):
            raise RouteUpdateError("managed console route does not match the fixed route contract")
        return start, finish

    route_hits = [i for i, (_, _, line) in enumerate(lines) if re.match(r"^[ \t]*handle_path[ \t]+/console/\*[ \t]*\{[ \t]*$", line)]
    if len(route_hits) > 1:
        raise RouteUpdateError("multiple /console route handlers found")
    if route_hits:
        route_index = route_hits[0]
        route_start = route_index
        if route_index >= 2 and "@consoleRoot path /console" in lines[route_index - 2][2] and "redir @consoleRoot /console/ 308" in lines[route_index - 1][2]:
            route_start = route_index - 2
        opening = site_text.find("{", lines[route_index][0], lines[route_index][1])
        closing = _matching_brace(site_text, opening)
        route_end = closing + 1
        if route_end < len(site_text) and site_text[route_end:route_end + 1] == "\n":
            route_end += 1
        block = site_text[lines[route_start][0]:route_end]
        required = ("@consoleRoot path /console", "redir @consoleRoot /console/ 308",
                    "root * " + ROOT, "try_files {path} /index.html", "file_server")
        if any(item not in block for item in required):
            raise RouteUpdateError("existing /console route differs from the expected static-only contract")
        return lines[route_start][0], route_end

    default_hits = [i for i, (_, _, line) in enumerate(lines) if re.match(r"^[ \t]*handle[ \t]*\{[ \t]*$", line)]
    if len(default_hits) != 1:
        raise RouteUpdateError("expected exactly one default site handler for safe route insertion")
    return None


def render_config(original: str) -> str:
    _, opening, closing = _site_bounds(original)
    site = original[opening + 1:closing]
    region = _route_region(site)
    lines = _line_bounds(site, 0, len(site))
    default_hits = [i for i, (_, _, line) in enumerate(lines) if re.match(r"^[ \t]*handle[ \t]*\{[ \t]*$", line)]
    if len(default_hits) != 1:
        raise RouteUpdateError("expected exactly one default site handler")
    default_start = lines[default_hits[0]][0]
    if region is None:
        new_site = site[:default_start] + ROUTE + site[default_start:]
    else:
        if region[0] >= default_start or region[1] > default_start:
            raise RouteUpdateError("console route must remain before the default SPA handler")
        new_site = site[:region[0]] + ROUTE + site[region[1]:]
    return original[:opening + 1] + new_site + original[closing:]


def _run(argv: list[str], *, timeout: int = 20, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
        stderr=subprocess.PIPE if capture else subprocess.DEVNULL,
        timeout=timeout, check=False,
        env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"},
    )


def _validate(path: Path) -> None:
    result = _run(["/usr/bin/caddy", "validate", "--config", str(path), "--adapter", "caddyfile"])
    if result.returncode != 0:
        raise RouteUpdateError("candidate Caddy configuration failed validation")


def _probe() -> None:
    resolve = f"{DOMAIN}:443:127.0.0.1"
    base = ["--fail", "--silent", "--show-error", "--max-time", "12", "--resolve", resolve]
    page = _run(["/usr/bin/curl", *base, f"https://{DOMAIN}/console/"])
    if page.returncode != 0:
        raise RouteUpdateError("console HTML failed the local HTTPS probe")
    references = re.findall(rb"""(?:src|href)\s*=\s*["']([^"']+)["']""", page.stdout, re.IGNORECASE)
    javascript_paths = set()
    stylesheet_paths = set()
    for raw_reference in references:
        try:
            reference = raw_reference.decode("ascii")
        except UnicodeDecodeError:
            continue
        if reference == "./app.js":
            javascript_paths.add("/console/app.js")
        elif reference == "./styles.css":
            stylesheet_paths.add("/console/styles.css")
        elif re.fullmatch(r"/console/assets/[A-Za-z0-9._-]+\.js", reference):
            javascript_paths.add(reference)
        elif re.fullmatch(r"/console/assets/[A-Za-z0-9._-]+\.css", reference):
            stylesheet_paths.add(reference)
    if not javascript_paths or not stylesheet_paths:
        raise RouteUpdateError("console HTML must reference a same-origin allowlisted JavaScript and stylesheet asset")
    for asset_path in sorted(javascript_paths | stylesheet_paths):
        asset = _run(["/usr/bin/curl", *base, f"https://{DOMAIN}{asset_path}"])
        if asset.returncode != 0 or not asset.stdout:
            raise RouteUpdateError("console static asset failed the local HTTPS probe")
    home = _run(["/usr/bin/curl", *base, "-o", "/dev/null", f"https://{DOMAIN}/"])
    if home.returncode != 0:
        raise RouteUpdateError("existing PaperHarbor homepage probe failed")
    research = _run(["/usr/bin/curl", *base, "-o", "/dev/null", f"https://{DOMAIN}/research/altcoin-research.json"])
    if research.returncode != 0:
        raise RouteUpdateError("existing public research endpoint probe failed")

def _write_exclusive(path: Path, data: bytes, mode: int, uid: int, gid: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
    try:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(fd)


def _atomic_restore(backup: Path, config: Path, mode: int, uid: int, gid: int) -> None:
    fd, name = tempfile.mkstemp(prefix=".Caddyfile.rollback.", dir=str(config.parent))
    temp = Path(name)
    try:
        os.fchown(fd, uid, gid)
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as stream, backup.open("rb") as source:
            shutil.copyfileobj(source, stream)
            stream.flush()
            os.fsync(stream.fileno())
        _validate(temp)
        os.replace(temp, config)
        dir_fd = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        reloaded = _run(["/usr/bin/systemctl", "reload", "caddy"], timeout=30, capture=True)
        active = _run(["/usr/bin/systemctl", "is-active", "--quiet", "caddy"], timeout=10)
        if reloaded.returncode != 0 or active.returncode != 0:
            raise RouteUpdateError("Caddy rollback reload or active-state check failed")
    finally:
        temp.unlink(missing_ok=True)


def update(config: Path = CONFIG) -> str:
    if os.geteuid() != 0:
        raise RouteUpdateError("route updater must run as root")
    info = os.lstat(config)
    parent_info = os.lstat(config.parent)
    if (not stat.S_ISDIR(parent_info.st_mode) or stat.S_ISLNK(parent_info.st_mode)
            or parent_info.st_uid != 0 or parent_info.st_gid != 0 or (parent_info.st_mode & 0o022)):
        raise RouteUpdateError("Caddy config directory must be root-owned and not writable by group/others")
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_gid != 0
            or info.st_nlink != 1 or (info.st_mode & 0o022)):
        raise RouteUpdateError("Caddyfile must be a root-owned, single-link regular file not writable by group/others")
    original_bytes = config.read_bytes()
    try:
        original = original_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RouteUpdateError("Caddyfile must be UTF-8") from exc
    candidate_text = render_config(original)
    if candidate_text == original:
        _validate(config)
        _probe()
        return "BINANCE_CONSOLE_CADDY_ROUTE_ALREADY_CURRENT"

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = config.parent / f"{BACKUP_PREFIX}{timestamp}.{os.getpid()}.bak"
    _write_exclusive(backup, original_bytes, 0o600, 0, 0)

    fd, name = tempfile.mkstemp(prefix=".Caddyfile.console-candidate.", dir=str(config.parent))
    candidate = Path(name)
    swapped = False
    try:
        os.fchown(fd, info.st_uid, info.st_gid)
        os.fchmod(fd, stat.S_IMODE(info.st_mode))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(candidate_text)
            stream.flush()
            os.fsync(stream.fileno())
        _validate(candidate)
        os.replace(candidate, config)
        swapped = True
        dir_fd = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        reloaded = _run(["/usr/bin/systemctl", "reload", "caddy"], timeout=30)
        if reloaded.returncode != 0:
            raise RouteUpdateError("Caddy reload failed")
        active = _run(["/usr/bin/systemctl", "is-active", "--quiet", "caddy"], timeout=10)
        if active.returncode != 0:
            raise RouteUpdateError("Caddy is not active after reload")
        _probe()
        return f"BINANCE_CONSOLE_CADDY_ROUTE_SUCCESS backup={backup.name}"
    except Exception:
        if swapped:
            _atomic_restore(backup, config, stat.S_IMODE(info.st_mode), info.st_uid, info.st_gid)
        raise
    finally:
        candidate.unlink(missing_ok=True)


def main() -> int:
    lock_fd = None
    try:
        if len(sys.argv) != 1:
            raise RouteUpdateError("route updater does not accept arguments")
        if os.geteuid() != 0:
            raise RouteUpdateError("route updater must run as root")
        runtime_info = os.lstat(LOCK_PATH.parent)
        if (not stat.S_ISDIR(runtime_info.st_mode) or stat.S_ISLNK(runtime_info.st_mode)
                or runtime_info.st_uid != 0 or runtime_info.st_gid != 0 or (runtime_info.st_mode & 0o022)):
            raise RouteUpdateError("runtime lock directory must be root-owned and protected")
        lock_fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        lock_info = os.fstat(lock_fd)
        if (not stat.S_ISREG(lock_info.st_mode) or lock_info.st_uid != 0 or lock_info.st_gid != 0
                or lock_info.st_nlink != 1 or stat.S_IMODE(lock_info.st_mode) != 0o600):
            raise RouteUpdateError("route updater lock file is unsafe")
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = update()
        _audit("success")
        print(result)
        return 0
    except (OSError, RouteUpdateError, subprocess.TimeoutExpired) as exc:
        _audit(type(exc).__name__)
        print("BINANCE_CONSOLE_CADDY_ROUTE_FAILED", file=sys.stderr)
        return 1
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


if __name__ == "__main__":
    raise SystemExit(main())
