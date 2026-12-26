#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

UNIT="binance-control-api.service"
LOAD_STATE="$(systemctl show --property=LoadState --value "$UNIT" 2>/dev/null || true)"
if [[ -z "$LOAD_STATE" || "$LOAD_STATE" == "not-found" ]]; then
    echo "Isolated control API unit is not installed; no changes were needed."
    exit 0
fi

# Affect only the isolated control API. Never hide a failed stop operation.
systemctl stop "$UNIT"
ACTIVE_STATE="$(systemctl show --property=ActiveState --value "$UNIT" 2>/dev/null || printf 'unknown')"
if [[ "$ACTIVE_STATE" != "inactive" && "$ACTIVE_STATE" != "failed" ]]; then
    echo "Control API stop could not be verified (ActiveState=$ACTIVE_STATE); unit was retained." >&2
    exit 1
fi

systemctl disable "$UNIT"
systemctl reset-failed "$UNIT" || true
echo "Isolated control API is confirmed stopped and disabled. Other services, environment files, credentials, and Caddy configuration were left untouched."
