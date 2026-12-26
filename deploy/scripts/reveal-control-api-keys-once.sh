#!/usr/bin/env bash
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

python3 - <<'PY'
import datetime
import grp
import hashlib
import json
import os
import re
import shlex
import stat
import sys

env_file = "/etc/binance-ai-trader-control-api/control-api.env"
env_dir = "/etc/binance-ai-trader-control-api"

if not sys.stdin.isatty() or not sys.stdout.isatty():
    raise SystemExit("Refusing non-interactive output; run directly in a private terminal.")
directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
if hasattr(os, "O_NOFOLLOW"):
    directory_flags |= os.O_NOFOLLOW
try:
    directory_fd = os.open(env_dir, directory_flags)
except OSError:
    raise SystemExit("Credential directory is missing or unsafe.") from None
directory_stat = os.fstat(directory_fd)
gid = grp.getgrnam("binance-control-api").gr_gid
if (directory_stat.st_uid, directory_stat.st_gid, stat.S_IMODE(directory_stat.st_mode)) != (0, gid, 0o750):
    os.close(directory_fd)
    raise SystemExit("Credential directory must be root:binance-control-api mode 0750.")

file_flags = os.O_RDONLY
if hasattr(os, "O_NOFOLLOW"):
    file_flags |= os.O_NOFOLLOW
try:
    credential_fd = os.open("control-api.env", file_flags, dir_fd=directory_fd)
except OSError:
    os.close(directory_fd)
    raise SystemExit("Credential file is missing or unsafe.") from None
file_stat = os.fstat(credential_fd)
if (file_stat.st_uid, file_stat.st_gid, stat.S_IMODE(file_stat.st_mode)) != (0, gid, 0o640):
    os.close(credential_fd)
    os.close(directory_fd)
    raise SystemExit("Credential file must be root:binance-control-api mode 0640.")
values = {}
with os.fdopen(credential_fd, encoding="utf-8") as stream:
    for number, raw in enumerate(stream, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = shlex.split(line, comments=False, posix=True)
        if len(parts) != 1 or "=" not in parts[0]:
            os.close(directory_fd)
            raise SystemExit(f"Invalid credential file syntax on line {number}.")
        key, value = parts[0].split("=", 1)
        if key in values:
            os.close(directory_fd)
            raise SystemExit(f"Duplicate setting {key}.")
        values[key] = value

read_keys = [item.strip() for item in values.get("PAPER_API_KEYS", "").split(",") if item.strip()]
try:
    admin_map = json.loads(values.get("PAPER_ADMIN_OPERATOR_KEYS", ""))
except (TypeError, ValueError):
    raise SystemExit("Named administrator credential configuration is invalid.") from None

if len(read_keys) != 1 or not re.fullmatch(r"[0-9a-f]{64}", read_keys[0]):
    raise SystemExit("Expected exactly one 256-bit hexadecimal read-only key.")
if not isinstance(admin_map, dict) or set(admin_map) != {"risk-admin"}:
    raise SystemExit("Expected exactly one named risk-admin key.")
admin_key = admin_map["risk-admin"]
if not isinstance(admin_key, str) or not re.fullmatch(r"[0-9a-f]{64}", admin_key):
    raise SystemExit("Named administrator key is invalid.")
if read_keys[0] == admin_key:
    raise SystemExit("Read-only and administrator keys must be different.")

fingerprint = hashlib.sha256((read_keys[0] + ":" + admin_key).encode("utf-8")).hexdigest()
marker = f"control-api.keys-shown.{fingerprint}"
try:
    os.stat(marker, dir_fd=directory_fd, follow_symlinks=False)
except FileNotFoundError:
    pass
else:
    os.close(directory_fd)
    raise SystemExit("This credential pair has already been displayed once. Rotate it if it was lost.")

confirmation = input("This displays both secrets once on this terminal. Type DISPLAY ONCE to continue: ")
if confirmation != "DISPLAY ONCE":
    raise SystemExit("Cancelled; no credentials were displayed.")

flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
try:
    fd = os.open(marker, flags, 0o600, dir_fd=directory_fd)
except FileExistsError:
    raise SystemExit("Credentials have already been displayed once.") from None
try:
    os.fchown(fd, 0, 0)
    os.fchmod(fd, 0o600)
    os.write(fd, (datetime.datetime.now(datetime.timezone.utc).isoformat() + "\n").encode())
    os.fsync(fd)
finally:
    os.close(fd)
try:
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)

print("\nREAD-ONLY API KEY (paste only into the read-only login field):")
print(read_keys[0])
print("\nADMINISTRATOR KEY (paste only into the administrator field):")
print(admin_key)
print("\nCopy these directly into the HTTPS dashboard. Do not screenshot, log, email, or paste them into chat.")
print("This one-time display is now consumed. If either key is lost, rotate credentials; this script will not display them again.")
PY
