#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${CONTROL_API_ENV_FILE:-/etc/binance-ai-trader/control-api.env}"
UNIT_FILE="$APP_DIR/deploy/systemd/binance-control-api.service"
PORT="8000"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi
id binance-control-api >/dev/null 2>&1 || { echo "Missing system user binance-control-api." >&2; exit 1; }
[[ -x "$APP_DIR/.venv/bin/python" ]] || { echo "Missing project virtualenv Python." >&2; exit 1; }
[[ -f "$ENV_FILE" ]] || { echo "Missing $ENV_FILE." >&2; exit 1; }
[[ "$(stat -c '%U:%G:%a' "$ENV_FILE")" == "root:binance-control-api:640" ]] || {
    echo "Environment file must be root:binance-control-api mode 0640." >&2
    exit 1
}
if grep -Eq '^(BINANCE_|OPENAI_API_KEY=|DEEPSEEK_API_KEY=|AI_|PAPER_RUNTIME_)' "$ENV_FILE"; then
    echo "Control API environment must not contain exchange/AI credentials or runtime switches." >&2
    exit 1
fi
PORT="$(awk -F= '$1 == "API_PORT" {print $2; exit}' "$ENV_FILE")"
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
