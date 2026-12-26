#!/usr/bin/env bash
set -euo pipefail

if [[ "$EUID" -ne 0 ]]; then
    echo "Run with sudo/root." >&2
    exit 1
fi

GROUP="binance-control-api"
USER="binance-control-api"

if getent group "$GROUP" >/dev/null; then
    GROUP_ENTRY="$(getent group "$GROUP")"
    GROUP_GID="$(printf '%s\n' "$GROUP_ENTRY" | cut -d: -f3)"
    [[ "$GROUP_GID" =~ ^[0-9]+$ ]] || { echo "Invalid dedicated group entry." >&2; exit 1; }
else
    groupadd --system "$GROUP"
fi

if id "$USER" >/dev/null 2>&1; then
    USER_ENTRY="$(getent passwd "$USER")"
    USER_GID="$(printf '%s\n' "$USER_ENTRY" | cut -d: -f4)"
    USER_HOME="$(printf '%s\n' "$USER_ENTRY" | cut -d: -f6)"
    USER_SHELL="$(printf '%s\n' "$USER_ENTRY" | cut -d: -f7)"
    EXPECTED_GID="$(getent group "$GROUP" | cut -d: -f3)"
    [[ "$USER_GID" == "$EXPECTED_GID" && "$USER_HOME" == "/nonexistent" && "$USER_SHELL" == "/usr/sbin/nologin" ]] || {
        echo "Existing $USER account does not match the required locked-down identity; refusing to modify it." >&2
        exit 1
    }
else
    useradd --system --gid "$GROUP" --home-dir /nonexistent --no-create-home --shell /usr/sbin/nologin "$USER"
fi

[[ "$(id -Gn "$USER")" == "$GROUP" ]] || {
    echo "Service account must belong only to its dedicated group; refusing supplementary group access." >&2
    exit 1
}
[[ "$(getent passwd "$USER" | cut -d: -f7)" == "/usr/sbin/nologin" ]] || {
    echo "Service account must not have an interactive shell." >&2
    exit 1
}

echo "Dedicated non-login control API account and group are ready."
echo "No application files, credentials, systemd units, or running services were changed."
