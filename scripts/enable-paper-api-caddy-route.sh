#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

CADDYFILE="/etc/caddy/Caddyfile"
[[ "$EUID" -eq 0 ]] || { echo "Run this one-time Caddy route change as root." >&2; exit 1; }
[[ -f "$CADDYFILE" && ! -L "$CADDYFILE" ]] || { echo "Caddyfile is missing or unsafe." >&2; exit 1; }
systemctl is-active --quiet caddy || { echo "Caddy must be active." >&2; exit 1; }
caddy validate --config "$CADDYFILE"

backup="$CADDYFILE.before-paper-api-auth.$(date -u +%Y%m%dT%H%M%SZ).$$"
[[ ! -e "$backup" && ! -L "$backup" ]] || { echo "Backup path already exists." >&2; exit 1; }
cp --preserve=all --no-clobber "$CADDYFILE" "$backup"
cmp -s "$CADDYFILE" "$backup" || { echo "Caddyfile backup verification failed." >&2; exit 1; }

python3 - "$CADDYFILE" <<'PY'
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

path = Path(sys.argv[1])
info = os.lstat(path)
if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1:
    raise SystemExit("Caddyfile identity is unsafe")
fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
try:
    opened = os.fstat(fd)
    if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
        raise SystemExit("Caddyfile changed while opening")
    chunks = []
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            break
        chunks.append(chunk)
    source = b"".join(chunks).decode("utf-8")
finally:
    os.close(fd)

pattern = re.compile(
    r'(?m)^(?P<i>[ \t]*)@blocked path /api /api/\* /healthz\r?\n'
    r'(?P=i)handle @blocked \{\r?\n'
    r'(?P=i)[ \t]+respond "Not Found" 404\r?\n'
    r'(?P=i)\}\r?\n?'
)
matches = list(pattern.finditer(source))
if len(matches) != 1:
    raise SystemExit("Expected exactly one existing API-block rule; no changes made")
indent = matches[0].group("i")
replacement = (
    f"{indent}@paperApi path /api/v1/*\n"
    f"{indent}handle @paperApi {{\n"
    f"{indent}    reverse_proxy 127.0.0.1:8000\n"
    f"{indent}}}\n"
    f"{indent}@blocked path /api /api/* /healthz\n"
    f"{indent}handle @blocked {{\n"
    f'{indent}    respond "Not Found" 404\n'
    f"{indent}}}\n"
)
updated = source[:matches[0].start()] + replacement + source[matches[0].end():]
if updated == source:
    raise SystemExit("Caddyfile already has the requested route")

fd, temporary = tempfile.mkstemp(prefix=".Caddyfile-paper-api-", dir=path.parent)
try:
    os.fchown(fd, info.st_uid, info.st_gid)
    os.fchmod(fd, stat.S_IMODE(info.st_mode))
    data = updated.encode("utf-8")
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short Caddyfile write")
        view = view[written:]
    os.fsync(fd)
    os.close(fd)
    fd = -1
    os.replace(temporary, path)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)
finally:
    if fd >= 0:
        os.close(fd)
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
PY

if ! caddy validate --config "$CADDYFILE"; then
  cp --preserve=all "$backup" "$CADDYFILE"
  caddy validate --config "$CADDYFILE"
  exit 1
fi
if ! systemctl reload caddy; then
  cp --preserve=all "$backup" "$CADDYFILE"
  caddy validate --config "$CADDYFILE"
  systemctl reload caddy || true
  exit 1
fi
systemctl is-active --quiet caddy
echo "PAPER_API_CADDY_ROUTE_ENABLED"
echo "Only /api/v1/* is proxied to 127.0.0.1:8000; /api and /healthz remain blocked."
echo "Backup retained: $backup"
echo "The Paper API was not restarted."
