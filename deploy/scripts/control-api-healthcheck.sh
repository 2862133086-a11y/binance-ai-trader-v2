#!/usr/bin/env bash
set -euo pipefail

URL="${CONTROL_API_HEALTH_URL:-http://127.0.0.1:8000/healthz}"
ATTEMPTS="${CONTROL_API_HEALTH_ATTEMPTS:-15}"
DELAY="${CONTROL_API_HEALTH_DELAY_SECONDS:-1}"

for ((i=1; i<=ATTEMPTS; i++)); do
    if payload="$(curl --fail --silent --show-error --max-time 2 "$URL" 2>/dev/null)"; then
        if printf '%s' "$payload" | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
except (ValueError, TypeError):
    raise SystemExit(1)
raise SystemExit(0 if data.get("status") == "ok" and data.get("mode") == "paper_only" else 1)
'; then
            printf '%s\n' "control API liveness check passed"
            exit 0
        fi
    fi
    sleep "$DELAY"
done

printf '%s\n' "control API liveness check failed" >&2
exit 1
