#!/usr/bin/env bash
set -Eeuo pipefail

# This key is intentionally limited to a harmless connectivity probe.
# The command is enforced by authorized_keys; never broaden it to a shell.
if [[ "${SSH_ORIGINAL_COMMAND:-}" != "true" ]]; then
  echo "拒绝：此 SSH 密钥仅允许执行连接检查。" >&2
  exit 126
fi

printf '%s\n' "VPS_SSH_CONNECTIVITY_OK"
exit 0
