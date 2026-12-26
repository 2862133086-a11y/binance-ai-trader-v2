#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="/etc/binance-ai-trader-control-api/control-api.env"
UNIT_FILE="$APP_DIR/deploy/systemd/binance-control-api.service"
UNIT_DST="/etc/systemd/system/binance-control-api.service"
PORT="8000"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi
[[ "$APP_DIR" == "/opt/binance-ai-trader-v2" ]] || { echo "Repository must be installed at /opt/binance-ai-trader-v2 to match the systemd unit." >&2; exit 1; }
if [[ -e "$UNIT_DST" || -L "$UNIT_DST" ]]; then
    echo "A systemd unit already exists at $UNIT_DST; refusing to overwrite or adopt it." >&2
    exit 1
fi
UNIT_LOAD_STATE="$(systemctl show --property=LoadState --value binance-control-api.service 2>/dev/null || true)"
if [[ -n "$UNIT_LOAD_STATE" && "$UNIT_LOAD_STATE" != "not-found" ]]; then
    echo "A binance-control-api.service unit is already installed (LoadState=$UNIT_LOAD_STATE); refusing to replace it." >&2
    exit 1
fi
id binance-control-api >/dev/null 2>&1 || { echo "Missing system user binance-control-api." >&2; exit 1; }
getent group binance-control-api >/dev/null || { echo "Missing system group binance-control-api." >&2; exit 1; }
[[ "$(id -Gn binance-control-api)" == "binance-control-api" ]] || {
    echo "Control API service account must belong only to its dedicated group; refusing supplementary group access." >&2
    exit 1
}
[[ -x "$APP_DIR/.venv/bin/python" ]] || { echo "Missing project virtualenv Python." >&2; exit 1; }
command -v runuser >/dev/null 2>&1 || { echo "Missing runuser for service-account preflight." >&2; exit 1; }
runuser -u binance-control-api -- test -x "$APP_DIR/.venv/bin/python" || { echo "Service account cannot execute the project virtualenv Python." >&2; exit 1; }
[[ -s "$APP_DIR/backend/api/control_server.py" ]] || { echo "Control API source is missing or empty." >&2; exit 1; }
runuser -u binance-control-api -- test -r "$APP_DIR/backend/api/control_server.py" || { echo "Service account cannot read the control API source." >&2; exit 1; }
runuser -u binance-control-api -- bash -c 'cd "$1" && "$1/.venv/bin/python" -c "import backend.api.control_server as module; assert callable(getattr(module, \"main\", None))"' _ "$APP_DIR" || { echo "Control API module must import successfully and expose a callable main() for the service account." >&2; exit 1; }
ENV_DIR="$(dirname "$ENV_FILE")"
[[ ! -L "$ENV_DIR" && -d "$ENV_DIR" ]] || {
    echo "Credential directory must be a real directory, not a symlink." >&2
    exit 1
}
[[ "$(stat -c '%U:%G:%a' "$ENV_DIR")" == "root:binance-control-api:750" ]] || {
    echo "Credential directory must be root:binance-control-api mode 0750." >&2
    exit 1
}
[[ ! -L "$ENV_FILE" && -f "$ENV_FILE" ]] || {
    echo "Credential file must be a regular file, not a symlink." >&2
    exit 1
}
[[ "$(stat -c '%U:%G:%a' "$ENV_FILE")" == "root:binance-control-api:640" ]] || {
    echo "Environment file must be root:binance-control-api mode 0640." >&2
    exit 1
}
runuser -u binance-control-api -- test -r "$ENV_FILE" || {
    echo "Control API service account cannot read the credential file." >&2
    exit 1
}

# Fail closed: only the dedicated control-plane settings are accepted.
# Values are never printed, and no environment file is sourced by this script.
python3 - "$ENV_FILE" <<'PY'
import re
import sys

allowed = {
    "PAPER_API_KEYS",
    "PAPER_ADMIN_KEYS",
    "PAPER_ADMIN_OPERATOR_KEYS",
    "PAPER_ALERT_OPERATOR_KEYS",
    "PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS",
    "API_HOST",
    "API_PORT",
    "API_LOG_LEVEL",
    "API_CORS_ORIGINS",
    "PAPER_API_RATE_LIMIT_REQUESTS",
    "PAPER_API_RATE_LIMIT_WINDOW_SECONDS",
    "PAPER_API_RATE_LIMIT_MAX_CLIENTS",
}
values = {}
with open(sys.argv[1], encoding="utf-8") as stream:
    for number, raw in enumerate(stream, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(.*)", line)
        if not match:
            raise SystemExit(f"Invalid environment-file syntax on line {number}.")
        key, value = match.groups()
        if key not in allowed:
            raise SystemExit(f"Unsupported setting {key}; control API environment is allowlist-only.")
        if key in values:
            raise SystemExit(f"Duplicate setting {key}.")
        values[key] = value.strip().strip('"').strip("'")

if not values.get("PAPER_API_KEYS"):
    raise SystemExit("PAPER_API_KEYS must be configured.")
if not values.get("PAPER_ADMIN_OPERATOR_KEYS"):
    raise SystemExit("PAPER_ADMIN_OPERATOR_KEYS must be configured.")
if values.get("PAPER_ADMIN_KEYS"):
    raise SystemExit("Shared PAPER_ADMIN_KEYS is forbidden; use named admin keys only.")
if values.get("PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS", "").lower() != "true":
    raise SystemExit("PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS must be true.")
if values.get("API_HOST", "127.0.0.1") != "127.0.0.1":
    raise SystemExit("API_HOST must be 127.0.0.1.")
port = values.get("API_PORT", "8000")
if not port.isdecimal() or not 1 <= int(port) <= 65535:
    raise SystemExit("API_PORT must be an integer from 1 to 65535.")
PY

PORT="$(awk -F= '$1 == "API_PORT" {gsub(/[[:space:]\047\042]/, "", $2); print $2; exit}' "$ENV_FILE")"
PORT="${PORT:-8000}"
[[ "$PORT" =~ ^[0-9]+$ ]] || { echo "Invalid API_PORT in environment file." >&2; exit 1; }
[[ -f "$UNIT_FILE" ]] || { echo "Missing systemd unit template." >&2; exit 1; }
systemd-analyze verify "$UNIT_FILE"
"$APP_DIR/.venv/bin/python" - "$APP_DIR/backend/api/control_server.py" <<'PY'
import ast
import pathlib
import sys
ast.parse(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
print("control_server.py syntax check passed")
PY
if ! systemctl is-active --quiet binance-control-api.service; then
    if ss -ltnH "sport = :$PORT" | grep -q .; then
        echo "TCP port $PORT is already occupied; refusing to start a second listener." >&2
        exit 1
    fi
fi
echo "control API preflight passed"
