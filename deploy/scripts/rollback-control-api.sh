#!/usr/bin/env bash
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

# Deliberately affect only the isolated control API unit.
systemctl disable --now binance-control-api.service || true
systemctl reset-failed binance-control-api.service || true
echo "Isolated control API stopped and disabled. Other services, env files and Caddy were left untouched."
