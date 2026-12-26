#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="/etc/binance-ai-trader/control-api.env"
SERVICE_GROUP="binance-control-api"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi
if ! getent group "$SERVICE_GROUP" >/dev/null; then
    echo "Missing service group $SERVICE_GROUP; create the dedicated service account first." >&2
    exit 1
fi
if [[ -e "$ENV_FILE" || -L "$ENV_FILE" ]]; then
    echo "Refusing to overwrite existing credentials at $ENV_FILE." >&2
    exit 1
fi

install -d -o root -g "$SERVICE_GROUP" -m 0750 "$(dirname "$ENV_FILE")"

python3 - "$ENV_FILE" "$SERVICE_GROUP" <<'PY'
import grp
import os
import secrets
import sys

path, group_name = sys.argv[1:]
gid = grp.getgrnam(group_name).gr_gid
read_key = secrets.token_hex(32)
admin_key = secrets.token_hex(32)
content = (
    "# Generated locally. Do not copy secrets into chat, Git, screenshots, or the frontend.\n"
    f"PAPER_API_KEYS={read_key}\n"
    f"PAPER_ADMIN_OPERATOR_KEYS={{\"risk-admin\":\"{admin_key}\"}}\n"
    "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true\n"
    "API_HOST=127.0.0.1\n"
    "API_PORT=8000\n"
    "API_LOG_LEVEL=info\n"
    "API_CORS_ORIGINS=\n"
    "PAPER_API_RATE_LIMIT_REQUESTS=120\n"
    "PAPER_API_RATE_LIMIT_WINDOW_SECONDS=60\n"
    "PAPER_API_RATE_LIMIT_MAX_CLIENTS=10000\n"
)
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
if hasattr(os, "O_NOFOLLOW"):
    flags |= os.O_NOFOLLOW
fd = os.open(path, flags, 0o640)
try:
    os.fchown(fd, 0, gid)
    os.fchmod(fd, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
        stream.write(content)
        stream.flush()
        os.fsync(fd)
finally:
    os.close(fd)
directory_fd = os.open(os.path.dirname(path), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
try:
    os.fsync(directory_fd)
finally:
    os.close(directory_fd)
PY

if [[ "$(stat -c '%U:%G:%a' "$ENV_FILE")" != "root:$SERVICE_GROUP:640" ]]; then
    echo "Credential file ownership or permissions are incorrect; do not start the API." >&2
    exit 1
fi

echo "Created separate 256-bit read-only and named-admin credentials at $ENV_FILE."
echo "Secret values were not printed. Back up this file securely; it cannot be regenerated to recover the same keys."
echo "The control API is still not installed or started by this script."
