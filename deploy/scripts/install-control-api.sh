#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT_SRC="$APP_DIR/deploy/systemd/binance-control-api.service"
UNIT_DST="/etc/systemd/system/binance-control-api.service"

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

"$APP_DIR/deploy/scripts/preflight-control-api.sh"
install -o root -g root -m 0644 "$UNIT_SRC" "$UNIT_DST"
systemctl daemon-reload
systemctl enable binance-control-api.service

if ! systemctl restart binance-control-api.service; then
    "$APP_DIR/deploy/scripts/rollback-control-api.sh" || true
    echo "Control API start failed; rollback executed." >&2
    exit 1
fi

if ! "$APP_DIR/deploy/scripts/control-api-healthcheck.sh"; then
    "$APP_DIR/deploy/scripts/rollback-control-api.sh" || true
    echo "Control API health check failed; rollback executed." >&2
    exit 1
fi

echo "Independent control API installed and healthy; no Paper Runtime was started."
