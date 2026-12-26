#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="$(cd "$(dirname "\${BASH_SOURCE[0]}")/../.." && pwd)"
UNIT_SRC="$APP_DIR/deploy/systemd/binance-control-api.service"
UNIT_DST="/etc/systemd/system/binance-control-api.service"
UNIT_TMP=""
UNIT_CREATED=0

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

cleanup() {
    local status=$?
    if [[ "$status" -ne 0 && "$UNIT_CREATED" -eq 1 ]]; then
        # Never remove the unit while systemd may still have its process active.
        # If stopping or state verification fails, preserve the unit for manual
        # recovery rather than risk leaving an untracked running service.
        if cmp -s "$UNIT_SRC" "$UNIT_DST"; then
            if systemctl stop binance-control-api.service; then
                local active_state
                active_state="$(systemctl show --property=ActiveState --value binance-control-api.service 2>/dev/null || printf 'unknown')"
                if [[ "$active_state" == "inactive" || "$active_state" == "failed" ]]; then
                    if systemctl disable binance-control-api.service; then
                        systemctl reset-failed binance-control-api.service || true
                        if cmp -s "$UNIT_SRC" "$UNIT_DST"; then
                            rm -f -- "$UNIT_DST"
                            systemctl daemon-reload || true
                            echo "Install failed; the stopped, newly installed control API unit was removed." >&2
                        else
                            echo "Install failed; unit file changed during cleanup, so it was left untouched." >&2
                        fi
                    else
                        echo "Install failed; service is stopped but could not be disabled. Unit file was retained for manual recovery." >&2
                    fi
                else
                    echo "Install failed; systemd reports ActiveState=$active_state after stop. Unit file was retained for manual recovery." >&2
                fi
            else
                echo "Install failed; systemd could not confirm the service stopped. Unit file was retained for manual recovery." >&2
            fi
        else
            echo "Install failed; unit file changed since installation, so cleanup left it untouched." >&2
        fi
    fi
    if [[ -n "$UNIT_TMP" && -f "$UNIT_TMP" && ! -L "$UNIT_TMP" ]]; then
        rm -f -- "$UNIT_TMP"
    fi
    exit "$status"
}
trap cleanup EXIT

"$APP_DIR/deploy/scripts/preflight-control-api.sh"

# Prepare beside the destination, then publish with a no-overwrite hard link.
# This closes the check-then-install race in which 'install' could overwrite a
# unit created after preflight.
UNIT_TMP="$(mktemp /etc/systemd/system/.binance-control-api.service.XXXXXXXX)"
install -o root -g root -m 0644 "$UNIT_SRC" "$UNIT_TMP"
if ! ln -T -- "$UNIT_TMP" "$UNIT_DST"; then
    echo "A unit appeared at $UNIT_DST; refusing to overwrite it." >&2
    exit 1
fi
UNIT_CREATED=1
rm -f -- "$UNIT_TMP"
UNIT_TMP=""

systemctl daemon-reload
systemctl enable binance-control-api.service
systemctl restart binance-control-api.service
"$APP_DIR/deploy/scripts/control-api-healthcheck.sh"

# From here onward this invocation has completed successfully; the unit is
# intentionally retained and managed by systemd.
UNIT_CREATED=0
echo "Independent control API installed and healthy; no Paper Runtime was started."
