#!/usr/bin/env bash
# One-time bootstrap for the isolated Binance console deploy identity.
# Run only after reviewing this exact script and its pinned helper checksums.
set -Eeuo pipefail
umask 077

readonly ACCOUNT="vps-deploy"
readonly HOME_DIR="/home/${ACCOUNT}"
readonly ROOT="/var/www/binance-console"
readonly RELEASES="${ROOT}/releases"
readonly STATE_ROOT="/var/lib/binance-console"
readonly INCOMING="${STATE_ROOT}/incoming"
readonly STATE="${STATE_ROOT}/state"
readonly LIBEXEC="/usr/local/libexec"
readonly RECEIVER_DEST="${LIBEXEC}/binance_console_receiver.py"
readonly INSTALLER_DEST="${LIBEXEC}/binance_console_installer.py"
readonly WRAPPER="/usr/local/sbin/binance-console-install"
readonly AUTH_KEYS="${HOME_DIR}/.ssh/authorized_keys"
readonly SUDOERS="/etc/sudoers.d/vps-deploy-console"
readonly SIGNING_DIR="/etc/binance-console"
readonly SIGNING_PUB="${SIGNING_DIR}/release-signing.pub"

# Replace these only when reviewing a new exact helper revision.
readonly EXPECTED_RECEIVER_SHA256="TO_BE_PINNED"
readonly EXPECTED_INSTALLER_SHA256="TO_BE_PINNED"

created_account=0
created_root=0
created_releases=0
created_state_root=0
created_incoming=0
created_state=0
created_signing_dir=0
created_receiver=0
created_installer=0
created_wrapper=0
created_authorized_keys=0
created_sudoers=0
sudoers_tmp=""

cleanup() {
  rc=$?
  if [[ $rc -ne 0 ]]; then
    [[ -n "$sudoers_tmp" ]] && rm -f -- "$sudoers_tmp"
    [[ $created_sudoers -eq 1 ]] && rm -f -- "$SUDOERS"
    [[ $created_authorized_keys -eq 1 ]] && rm -f -- "$AUTH_KEYS"
    [[ $created_wrapper -eq 1 ]] && rm -f -- "$WRAPPER"
    [[ $created_installer -eq 1 ]] && rm -f -- "$INSTALLER_DEST"
    [[ $created_receiver -eq 1 ]] && rm -f -- "$RECEIVER_DEST"
    [[ $created_signing_dir -eq 1 ]] && rm -f -- "$SIGNING_PUB"
    [[ $created_state -eq 1 ]] && rmdir -- "$STATE" 2>/dev/null || true
    [[ $created_incoming -eq 1 ]] && rmdir -- "$INCOMING" 2>/dev/null || true
    [[ $created_state_root -eq 1 ]] && rmdir -- "$STATE_ROOT" 2>/dev/null || true
    [[ $created_releases -eq 1 ]] && rmdir -- "$RELEASES" 2>/dev/null || true
    [[ $created_root -eq 1 ]] && rmdir -- "$ROOT" 2>/dev/null || true
    [[ $created_signing_dir -eq 1 ]] && rmdir -- "$SIGNING_DIR" 2>/dev/null || true
    if [[ $created_account -eq 1 ]]; then userdel -r "$ACCOUNT" >/dev/null 2>&1 || true; fi
    echo "BINANCE_CONSOLE_BOOTSTRAP_FAILED_ROLLBACK_ATTEMPTED" >&2
  fi
  exit "$rc"
}
trap cleanup EXIT

if [[ $# -ne 4 || $EUID -ne 0 ]]; then
  echo "Usage: sudo bash bootstrap-vps-console-deploy.sh <receiver.py> <installer.py> <deploy-ed25519.pub> <release-signing.pub>" >&2
  exit 2
fi
readonly RECEIVER_SOURCE="$1"
readonly INSTALLER_SOURCE="$2"
readonly DEPLOY_PUBLIC_KEY="$3"
readonly SIGNING_PUBLIC_KEY="$4"

for cmd in useradd userdel usermod install sha256sum ssh-keygen python3 sudo openssl visudo; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "Missing required command: $cmd" >&2; exit 1; }
done
getent group caddy >/dev/null || { echo "Required caddy group is missing." >&2; exit 1; }
getent group sudo >/dev/null || { echo "Required sudo group is missing." >&2; exit 1; }
getent passwd "$ACCOUNT" >/dev/null && { echo "Account already exists; refusing to modify it." >&2; exit 1; }
for path in "$HOME_DIR" "$ROOT" "$RELEASES" "$STATE_ROOT" "$INCOMING" "$STATE" "$SIGNING_DIR" "$RECEIVER_DEST" "$INSTALLER_DEST" "$WRAPPER" "$SUDOERS"; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "Refusing to adopt existing path: $path" >&2; exit 1; }
done
[[ -f "$RECEIVER_SOURCE" && ! -L "$RECEIVER_SOURCE" && -f "$INSTALLER_SOURCE" && ! -L "$INSTALLER_SOURCE" ]] || { echo "Helper source files must be regular non-symlink files." >&2; exit 1; }
[[ -f "$DEPLOY_PUBLIC_KEY" && ! -L "$DEPLOY_PUBLIC_KEY" && -f "$SIGNING_PUBLIC_KEY" && ! -L "$SIGNING_PUBLIC_KEY" ]] || { echo "Public key files must be regular non-symlink files." >&2; exit 1; }
[[ "$EXPECTED_RECEIVER_SHA256" != "TO_BE_PINNED" && "$EXPECTED_INSTALLER_SHA256" != "TO_BE_PINNED" ]] || { echo "Helper checksums have not been pinned." >&2; exit 1; }
[[ "$(sha256sum "$RECEIVER_SOURCE" | awk '{print $1}')" == "$EXPECTED_RECEIVER_SHA256" ]] || { echo "Receiver checksum mismatch." >&2; exit 1; }
[[ "$(sha256sum "$INSTALLER_SOURCE" | awk '{print $1}')" == "$EXPECTED_INSTALLER_SHA256" ]] || { echo "Installer checksum mismatch." >&2; exit 1; }
python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$RECEIVER_SOURCE"
python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$INSTALLER_SOURCE"

mapfile -t key_lines < "$DEPLOY_PUBLIC_KEY"
[[ ${#key_lines[@]} -eq 1 ]] || { echo "Deploy public-key file must contain exactly one line." >&2; exit 1; }
read -r key_type key_data key_comment <<< "${key_lines[0]}"
[[ "$key_type" == "ssh-ed25519" && "$key_data" =~ ^[A-Za-z0-9+/]+=*$ ]] || { echo "Only a valid ssh-ed25519 deploy key is accepted." >&2; exit 1; }
ssh-keygen -lf "$DEPLOY_PUBLIC_KEY" >/dev/null
openssl pkey -pubin -in "$SIGNING_PUBLIC_KEY" -text -noout 2>/dev/null | grep -q "ED25519" || { echo "Release signing key must be an Ed25519 PEM public key." >&2; exit 1; }

useradd --create-home --home-dir "$HOME_DIR" --shell /bin/sh --user-group "$ACCOUNT"
created_account=1
random_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
password_hash="$(printf '%s' "$random_password" | openssl passwd -6 -stdin)"
unset random_password
usermod --password "$password_hash" "$ACCOUNT"
unset password_hash
chown root:root "$HOME_DIR"
chmod 0755 "$HOME_DIR"
install -d -o root -g root -m 0755 "$HOME_DIR/.ssh"
printf 'command="/usr/bin/python3 -I -S %s",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding %s\n' "$RECEIVER_DEST" "$key_type $key_data" > "$AUTH_KEYS"
chown root:root "$AUTH_KEYS"
chmod 0644 "$AUTH_KEYS"
created_authorized_keys=1

install -d -o root -g root -m 0755 "$LIBEXEC"
install -o root -g root -m 0755 "$RECEIVER_SOURCE" "$RECEIVER_DEST"
created_receiver=1
install -o root -g root -m 0755 "$INSTALLER_SOURCE" "$INSTALLER_DEST"
created_installer=1
wrapper_tmp="$(mktemp /run/binance-console-install-wrapper.XXXXXX)"
printf '%s\n' '#!/bin/sh' 'exec /usr/bin/python3 -I -S /usr/local/libexec/binance_console_installer.py' > "$wrapper_tmp"
install -o root -g root -m 0755 "$wrapper_tmp" "$WRAPPER"
rm -f "$wrapper_tmp"
created_wrapper=1

install -d -o root -g caddy -m 0750 "$ROOT"
created_root=1
install -d -o root -g caddy -m 0750 "$RELEASES"
created_releases=1
install -d -o root -g root -m 0711 "$STATE_ROOT"
created_state_root=1
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$INCOMING"
created_incoming=1
install -d -o root -g root -m 0700 "$STATE"
created_state=1
install -d -o root -g root -m 0755 "$SIGNING_DIR"
created_signing_dir=1
install -o root -g root -m 0644 "$SIGNING_PUBLIC_KEY" "$SIGNING_PUB"

sudoers_tmp="$(mktemp /run/vps-deploy-sudoers.XXXXXX)"
printf '%s ALL=(root) NOPASSWD: %s ""\n' "$ACCOUNT" "$WRAPPER" > "$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
visudo -cf "$sudoers_tmp" >/dev/null
install -o root -g root -m 0440 "$sudoers_tmp" "$SUDOERS"
rm -f "$sudoers_tmp"
created_sudoers=1
visudo -cf "$SUDOERS" >/dev/null

if groups "$ACCOUNT" | grep -Eq '(^|[[:space:]])(sudo|wheel|caddy|systemd-journal)([[:space:]]|$)'; then
  echo "Unexpected privileged group membership." >&2
  exit 1
fi
sudo_listing="$(sudo -l -U "$ACCOUNT" 2>/dev/null)"
if grep -q 'ALL' <<< "$sudo_listing"; then
  echo "Unexpected broad sudo permission." >&2
  exit 1
fi
grep -F "$WRAPPER" <<< "$sudo_listing" >/dev/null || { echo "Exact installer sudo rule is missing." >&2; exit 1; }
[[ "$(stat -c '%U:%G:%a' "$RECEIVER_DEST")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$INSTALLER_DEST")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$WRAPPER")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$AUTH_KEYS")" == "root:root:644" ]]
[[ "$(stat -c '%U:%G:%a' "$INCOMING")" == "$ACCOUNT:$ACCOUNT:700" ]]
[[ "$(stat -c '%U:%G:%a' "$STATE_ROOT")" == "root:root:711" ]]
[[ "$(stat -c '%U:%G:%a' "$STATE")" == "root:root:700" ]]
[[ "$(stat -c '%U:%G:%a' "$SIGNING_PUB")" == "root:root:644" ]]

trap - EXIT
echo "BINANCE_CONSOLE_DEPLOY_BOOTSTRAP_INSTALLED"
echo "Next: verify forced-command rejection and run a signed harmless test bundle before any Caddy route is approved."
\\r'* ]] || { echo "Only a plain ssh-ed25519 deploy key is accepted." >&2; exit 1; }
ssh-keygen -lf "$DEPLOY_PUBLIC_KEY" >/dev/null
openssl pkey -pubin -in "$SIGNING_PUBLIC_KEY" -text -noout 2>/dev/null | grep -q "ED25519" || { echo "Release signing key must be an Ed25519 PEM public key." >&2; exit 1; }

useradd --create-home --home-dir "$HOME_DIR" --shell /bin/sh --user-group "$ACCOUNT"
created_account=1
random_password="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
password_hash="$(printf '%s' "$random_password" | openssl passwd -6 -stdin)"
unset random_password
usermod --password "$password_hash" "$ACCOUNT"
unset password_hash
chown root:root "$HOME_DIR"
chmod 0755 "$HOME_DIR"
install -d -o root -g root -m 0755 "$HOME_DIR/.ssh"
printf 'command="/usr/bin/python3 -I -S %s",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding %s\n' "$RECEIVER_DEST" "${key_lines[0]}" > "$AUTH_KEYS"
chown root:root "$AUTH_KEYS"
chmod 0644 "$AUTH_KEYS"
created_authorized_keys=1

install -d -o root -g root -m 0755 "$LIBEXEC"
install -o root -g root -m 0755 "$RECEIVER_SOURCE" "$RECEIVER_DEST"
created_receiver=1
install -o root -g root -m 0755 "$INSTALLER_SOURCE" "$INSTALLER_DEST"
created_installer=1
wrapper_tmp="$(mktemp /run/binance-console-install-wrapper.XXXXXX)"
printf '%s\n' '#!/bin/sh' 'exec /usr/bin/python3 -I -S /usr/local/libexec/binance_console_installer.py' > "$wrapper_tmp"
install -o root -g root -m 0755 "$wrapper_tmp" "$WRAPPER"
rm -f "$wrapper_tmp"
created_wrapper=1

install -d -o root -g caddy -m 0750 "$ROOT"
created_root=1
install -d -o root -g caddy -m 0750 "$RELEASES"
created_releases=1
install -d -o root -g root -m 0711 "$STATE_ROOT"
created_state_root=1
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$INCOMING"
created_incoming=1
install -d -o root -g root -m 0700 "$STATE"
created_state=1
install -d -o root -g root -m 0755 "$SIGNING_DIR"
created_signing_dir=1
install -o root -g root -m 0644 "$SIGNING_PUBLIC_KEY" "$SIGNING_PUB"

sudoers_tmp="$(mktemp /run/vps-deploy-sudoers.XXXXXX)"
printf '%s ALL=(root) NOPASSWD: %s ""\n' "$ACCOUNT" "$WRAPPER" > "$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
visudo -cf "$sudoers_tmp" >/dev/null
install -o root -g root -m 0440 "$sudoers_tmp" "$SUDOERS"
rm -f "$sudoers_tmp"
created_sudoers=1
visudo -cf "$SUDOERS" >/dev/null

if groups "$ACCOUNT" | grep -Eq '(^|[[:space:]])(sudo|caddy|systemd-journal)([[:space:]]|$)'; then
  echo "Unexpected privileged group membership." >&2
  exit 1
fi
if sudo -l -U "$ACCOUNT" 2>/dev/null | grep -q 'ALL'; then
  echo "Unexpected broad sudo permission." >&2
  exit 1
fi
[[ "$(stat -c '%U:%G:%a' "$RECEIVER_DEST")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$INSTALLER_DEST")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$WRAPPER")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$AUTH_KEYS")" == "root:root:644" ]]
[[ "$(stat -c '%U:%G:%a' "$INCOMING")" == "$ACCOUNT:$ACCOUNT:700" ]]
[[ "$(stat -c '%U:%G:%a' "$STATE_ROOT")" == "root:root:711" ]]
[[ "$(stat -c '%U:%G:%a' "$STATE")" == "root:root:700" ]]
[[ "$(stat -c '%U:%G:%a' "$SIGNING_PUB")" == "root:root:644" ]]

trap - EXIT
echo "BINANCE_CONSOLE_DEPLOY_BOOTSTRAP_INSTALLED"
echo "Next: verify forced-command rejection and run a signed harmless test bundle before any Caddy route is approved."
