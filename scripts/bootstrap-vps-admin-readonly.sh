#!/usr/bin/env bash
# One-time, narrowly scoped bootstrap for the read-only VPS admin agent.
# Run as root with two locally verified files: dispatcher.py and an Ed25519 public key.
set -Eeuo pipefail
umask 077

readonly ACCOUNT="vps-admin-ro"
readonly HOME_DIR="/home/${ACCOUNT}"
readonly SSH_DIR="${HOME_DIR}/.ssh"
readonly AUTH_KEYS="${SSH_DIR}/authorized_keys"
readonly DISPATCHER="/usr/local/libexec/vps_admin_dispatcher.py"
readonly EXPECTED_DISPATCHER_GIT_BLOB="2b3e48ccd5b15a94f41a191bbc6042447e09f5fd"

created_account=0
installed_dispatcher=0
cleanup() {
  rc=$?
  if [[ $rc -ne 0 ]]; then
    if [[ $installed_dispatcher -eq 1 ]]; then rm -f -- "$DISPATCHER"; fi
    if [[ $created_account -eq 1 ]]; then userdel -r "$ACCOUNT" >/dev/null 2>&1 || true; fi
    echo "BOOTSTRAP_FAILED_ROLLBACK_ATTEMPTED" >&2
  fi
  exit "$rc"
}
trap cleanup EXIT

if [[ $# -ne 2 ]]; then
  echo "Usage: sudo bash bootstrap-vps-admin-readonly.sh <dispatcher.py> <ed25519.pub>" >&2
  exit 2
fi
if [[ $EUID -ne 0 ]]; then
  echo "Run this script through sudo as root." >&2
  exit 2
fi
readonly DISPATCHER_SOURCE="$1"
readonly PUBLIC_KEY_FILE="$2"

for cmd in useradd userdel usermod install ssh-keygen python3 sudo openssl; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Missing required command: $cmd" >&2; exit 1; }
done
[[ -f "$DISPATCHER_SOURCE" && -f "$PUBLIC_KEY_FILE" ]] || { echo "Input file missing." >&2; exit 1; }
[[ ! -e "$DISPATCHER" ]] || { echo "Dispatcher destination already exists; refusing to overwrite." >&2; exit 1; }
if getent passwd "$ACCOUNT" >/dev/null; then
  echo "Account $ACCOUNT already exists; refusing to modify it." >&2
  exit 1
fi

actual_blob="$(python3 - "$DISPATCHER_SOURCE" <<'PY'
import hashlib
from pathlib import Path
import sys
data = Path(sys.argv[1]).read_bytes()
print(hashlib.sha1(b"blob " + str(len(data)).encode() + bytes([0]) + data).hexdigest())
PY
)"
[[ "$actual_blob" == "$EXPECTED_DISPATCHER_GIT_BLOB" ]] || { echo "Dispatcher Git blob pin mismatch." >&2; exit 1; }
python3 -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$DISPATCHER_SOURCE"

mapfile -t key_lines < "$PUBLIC_KEY_FILE"
[[ ${#key_lines[@]} -eq 1 ]] || { echo "Public-key file must contain exactly one line." >&2; exit 1; }
read -r key_type key_data key_comment <<< "${key_lines[0]}"
[[ "$key_type" == "ssh-ed25519" && -n "$key_data" ]] || { echo "Only a plain ssh-ed25519 public key is accepted." >&2; exit 1; }
[[ "${key_lines[0]}" != *$'\r'* ]] || { echo "Invalid public key line." >&2; exit 1; }
tmp_key="$(mktemp)"
printf '%s\n' "${key_lines[0]}" > "$tmp_key"
ssh-keygen -lf "$tmp_key" >/dev/null
rm -f "$tmp_key"

useradd --create-home --home-dir "$HOME_DIR" --shell /bin/sh --user-group "$ACCOUNT"
created_account=1
random_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
password_hash="$(printf '%s' "$random_password" | openssl passwd -6 -stdin)"
unset random_password
usermod --password "$password_hash" "$ACCOUNT"
unset password_hash

install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0755 "$DISPATCHER_SOURCE" "$DISPATCHER"
installed_dispatcher=1
install -d -o root -g root -m 0755 "$SSH_DIR"
printf 'command="/usr/bin/python3 -I -S %s",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding %s\n' "$DISPATCHER" "${key_lines[0]}" > "$AUTH_KEYS"
chown root:root "$AUTH_KEYS"
chmod 0644 "$AUTH_KEYS"
chown "$ACCOUNT:$ACCOUNT" "$HOME_DIR"
chmod 0750 "$HOME_DIR"

# Assertions: no sudoers grant, no broad journal group, immutable forced-command files.
id "$ACCOUNT"
if groups "$ACCOUNT" | grep -Eq '(^|[[:space:]])(sudo|wheel|systemd-journal)([[:space:]]|$)'; then
  echo "Unexpected privileged group membership." >&2
  exit 1
fi
if sudo -l -U "$ACCOUNT" 2>/dev/null | grep -q 'ALL'; then
  echo "Unexpected sudo permission." >&2
  exit 1
fi
[[ "$(stat -c '%U:%G:%a' "$DISPATCHER")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$AUTH_KEYS")" == "root:root:644" ]]
[[ "$(stat -c '%U:%G:%a' "$SSH_DIR")" == "root:root:755" ]]

trap - EXIT
echo "VPS_ADMIN_READONLY_BOOTSTRAP_INSTALLED"
echo "Next: verify key-only forced-command behavior locally before adding GitHub Environment secrets."
