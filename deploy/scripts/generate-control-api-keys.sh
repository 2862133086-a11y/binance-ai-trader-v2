#!/usr/bin/env bash
set -euo pipefail

ENV_FILE="/etc/binance-ai-trader-control-api/control-api.env"
SERVICE_GROUP="binance-control-api"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi
if ! id binance-control-api >/dev/null 2>&1 || ! getent group "$SERVICE_GROUP" >/dev/null; then
    echo "Missing dedicated service account or group; install the isolated control API account first." >&2
    exit 1
fi
if [[ "$(id -Gn binance-control-api)" != "$SERVICE_GROUP" ]]; then
    echo "The control API service account must belong only to $SERVICE_GROUP; refusing supplementary group access." >&2
    exit 1
fi
ENV_DIR="$(dirname "$ENV_FILE")"
if [[ -L "$ENV_DIR" ]]; then
    echo "Refusing to use a symlink as the credential directory." >&2
    exit 1
fi
if [[ -e "$ENV_FILE" || -L "$ENV_FILE" ]]; then
    echo "Refusing to overwrite existing credentials at $ENV_FILE." >&2
    exit 1
fi

if [[ -e "$ENV_DIR" ]]; then
    [[ -d "$ENV_DIR" && ! -L "$ENV_DIR" ]] || {
        echo "Credential directory must be a real directory; refusing to modify it." >&2
        exit 1
    }
    [[ "$(stat -c '%U:%G:%a' "$ENV_DIR")" == "root:$SERVICE_GROUP:750" ]] || {
        echo "Existing credential directory must already be root:$SERVICE_GROUP mode 0750; refusing to change its permissions." >&2
        exit 1
    }
    [[ -z "$(find "$ENV_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ]] || {
        echo "Existing credential directory is not empty; refusing to adopt it." >&2
        exit 1
    }
else
    install -d -o root -g "$SERVICE_GROUP" -m 0750 "$ENV_DIR"
fi

python3 - "$ENV_FILE" "$SERVICE_GROUP" <<'PY'
import grp
import os
import secrets
import sys
import tempfile

path, group_name = sys.argv[1:]
gid = grp.getgrnam(group_name).gr_gid
read_key = secrets.token_hex(32)
admin_key = secrets.token_hex(32)
content = (
    "# Generated locally. Do not copy secrets into chat, Git, screenshots, or the frontend.\n"
    f"PAPER_API_KEYS={read_key}\n"
    f"PAPER_ADMIN_OPERATOR_KEYS='{{\"risk-admin\":\"{admin_key}\"}}'\n"
    "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true\n"
    "API_HOST=127.0.0.1\n"
    "API_PORT=8000\n"
    "API_LOG_LEVEL=info\n"
    "API_CORS_ORIGINS=\n"
    "PAPER_API_RATE_LIMIT_REQUESTS=120\n"
    "PAPER_API_RATE_LIMIT_WINDOW_SECONDS=60\n"
    "PAPER_API_RATE_LIMIT_MAX_CLIENTS=10000\n"
)
directory = os.path.dirname(path)
fd, temporary_path = tempfile.mkstemp(prefix=".control-api.env.", dir=directory)
try:
    os.fchown(fd, 0, gid)
    os.fchmod(fd, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8", closefd=False) as stream:
        stream.write(content)
        stream.flush()
        os.fsync(fd)
    os.close(fd)
    fd = -1
    # Hard-link publication is atomic and fails if the destination already exists.
    os.link(temporary_path, path, follow_symlinks=False)
finally:
    if fd >= 0:
        os.close(fd)
    try:
        os.unlink(temporary_path)
    except FileNotFoundError:
        pass
directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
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
