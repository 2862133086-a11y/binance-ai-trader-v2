#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

ACCOUNT="binance-backend-deploy"
HOME_DIR="/var/lib/binance-backend-deploy"
LIBEXEC="/usr/local/libexec/binance-backend"
RELEASE_ROOT="/opt/binance-backend/releases"
TRUST_DIR="/etc/binance-backend-deploy"
STATE_DIR="/var/lib/binance-backend-deploy/state"
INCOMING_DIR="/var/lib/binance-backend-deploy/incoming"
STATUS_DIR="/var/lib/binance-backend-deploy/status"
PYTHON="/opt/binance-ai-trader-v2/.venv/bin/python"

usage() {
  echo "Usage: sudo bash $0 --expected-commit <40-char-main-sha> --deploy-public-key <ssh-ed25519.pub> --signing-public-key <ed25519-public.pem>" >&2
  exit 2
}
EXPECTED_COMMIT=""
DEPLOY_PUBLIC_KEY=""
SIGNING_PUBLIC_KEY=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --expected-commit) EXPECTED_COMMIT="${2:-}"; shift 2 ;;
    --deploy-public-key) DEPLOY_PUBLIC_KEY="${2:-}"; shift 2 ;;
    --signing-public-key) SIGNING_PUBLIC_KEY="${2:-}"; shift 2 ;;
    *) usage ;;
  esac
done
[[ "$EUID" -eq 0 ]] || { echo "Run this bootstrap as root." >&2; exit 1; }
[[ "$EXPECTED_COMMIT" =~ ^[a-f0-9]{40}$ ]] || usage
[[ -f "$DEPLOY_PUBLIC_KEY" && ! -L "$DEPLOY_PUBLIC_KEY" ]] || usage
[[ -f "$SIGNING_PUBLIC_KEY" && ! -L "$SIGNING_PUBLIC_KEY" ]] || usage

ROOT="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
ACTUAL_COMMIT="$(git -C "$ROOT" rev-parse HEAD)"
ORIGIN="$(git -C "$ROOT" config --get remote.origin.url)"
[[ "$ACTUAL_COMMIT" == "$EXPECTED_COMMIT" ]] || { echo "Source commit mismatch." >&2; exit 1; }
[[ "$ORIGIN" == *"2862133086-a11y/binance-ai-trader-v2"* ]] || { echo "Unexpected source repository." >&2; exit 1; }

for source in \
  scripts/binance_backend_receiver.py \
  scripts/enable-paper-api-caddy-route.sh \
  deploy/backend_release_bundle.py \
  deploy/backend_release_trust.py \
  deploy/binance_backend_installer.py \
  deploy/backend_release_activation.py \
  deploy/binance_backend_deploy_runner.py \
  deploy/set_paper_api_password.py \
  deploy/systemd/binance-backend-deploy.service \
  deploy/systemd/binance-backend-deploy.path; do
  [[ -f "$ROOT/$source" && ! -L "$ROOT/$source" ]] || { echo "Missing or unsafe source: $source" >&2; exit 1; }
done

[[ -x "$PYTHON" ]] || { echo "Existing Paper API virtualenv is unavailable." >&2; exit 1; }
"$PYTHON" -I -c 'import cryptography; print("BACKEND_CRYPTO_DEPENDENCY_OK")' >/dev/null
systemctl is-active --quiet binance-paper-api.service || { echo "Paper API must be active before preparing its isolated release channel." >&2; exit 1; }

ssh-keygen -lf "$DEPLOY_PUBLIC_KEY" >/dev/null
read -r KEY_TYPE KEY_DATA _ < "$DEPLOY_PUBLIC_KEY"
[[ "$KEY_TYPE" == "ssh-ed25519" && "$KEY_DATA" =~ ^[A-Za-z0-9+/]+=*$ ]] || { echo "Only an ssh-ed25519 deploy public key is accepted." >&2; exit 1; }
openssl pkey -pubin -in "$SIGNING_PUBLIC_KEY" -text -noout 2>/dev/null | grep -q "ED25519" || { echo "Signing public key must be Ed25519." >&2; exit 1; }
DER_TMP="$(mktemp)"
RAW_TMP="$(mktemp)"
trap 'rm -f "$DER_TMP" "$RAW_TMP"' EXIT
openssl pkey -pubin -in "$SIGNING_PUBLIC_KEY" -pubout -outform DER -out "$DER_TMP"
tail -c 32 "$DER_TMP" > "$RAW_TMP"
[[ "$(wc -c < "$RAW_TMP")" -eq 32 ]] || { echo "Signing public key encoding is invalid." >&2; exit 1; }
PUBLIC_HEX="$(od -An -v -tx1 "$RAW_TMP" | tr -d ' \n')"
KEY_ID="$(sha256sum "$RAW_TMP" | awk '{print substr($1,1,16)}')"

if id "$ACCOUNT" >/dev/null 2>&1; then
  echo "Dedicated backend deploy account already exists; refusing to overwrite its identity." >&2
  exit 1
fi
for path in "$HOME_DIR" "$LIBEXEC" "$RELEASE_ROOT" "$TRUST_DIR" "$STATE_DIR" "$INCOMING_DIR" "$STATUS_DIR" "/var/backups/binance-paper-api"; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "Refusing to overwrite existing path: $path" >&2; exit 1; }
done
for path in \
  /usr/local/sbin/binance-backend-deploy \
  /usr/local/sbin/binance-paper-api-set-password \
  /usr/local/sbin/enable-paper-api-caddy-route \
  /usr/local/libexec/binance-backend-receiver.py \
  /etc/systemd/system/binance-backend-deploy.service \
  /etc/systemd/system/binance-backend-deploy.path; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "Refusing to overwrite existing deployment component: $path" >&2; exit 1; }
done

useradd --system --home-dir "$HOME_DIR" --no-create-home --shell /bin/sh --user-group "$ACCOUNT"
passwd --lock "$ACCOUNT" >/dev/null
DEPLOY_GID="$(id -g "$ACCOUNT")"
install -d -o root -g root -m 0755 "$HOME_DIR"
install -d -o root -g root -m 0700 "$HOME_DIR/.ssh"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$INCOMING_DIR"
install -d -o root -g "$ACCOUNT" -m 0750 "$STATUS_DIR"
install -d -o root -g root -m 0700 "$STATE_DIR" "$TRUST_DIR"
install -d -o root -g root -m 0755 "$RELEASE_ROOT" "$LIBEXEC" "$LIBEXEC/deploy"
install -d -o root -g root -m 0700 /var/backups/binance-paper-api

printf 'command="/usr/bin/python3 -I -S /usr/local/libexec/binance-backend-receiver.py",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding ssh-ed25519 %s paper-api-backend-deploy\n' "$KEY_DATA" > "$HOME_DIR/.ssh/authorized_keys"
chown root:root "$HOME_DIR/.ssh/authorized_keys"
chmod 0600 "$HOME_DIR/.ssh/authorized_keys"

install -o root -g root -m 0644 "$ROOT/scripts/binance_backend_receiver.py" /usr/local/libexec/binance-backend-receiver.py
install -o root -g root -m 0755 "$ROOT/scripts/enable-paper-api-caddy-route.sh" /usr/local/sbin/enable-paper-api-caddy-route
for source in \
  backend_release_bundle.py \
  backend_release_trust.py \
  binance_backend_installer.py \
  backend_release_activation.py \
  binance_backend_deploy_runner.py; do
  install -o root -g root -m 0644 "$ROOT/deploy/$source" "$LIBEXEC/deploy/$source"
done
install -o root -g root -m 0644 "$ROOT/deploy/set_paper_api_password.py" "$LIBEXEC/set_paper_api_password.py"

python3 - "$TRUST_DIR/trusted-keys.json" "$KEY_ID" "$PUBLIC_HEX" <<'PY'
import json, os, sys
path, key_id, public_hex = sys.argv[1:]
data = {"schema": "binance-backend-trust-v1", "keys": {key_id: public_hex}}
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as stream:
    json.dump(data, stream, sort_keys=True, separators=(",", ":"))
PY
chown root:root "$TRUST_DIR/trusted-keys.json"
chmod 0600 "$TRUST_DIR/trusted-keys.json"

cat > /usr/local/sbin/binance-backend-deploy <<'SH'
#!/bin/sh
exec /opt/binance-ai-trader-v2/.venv/bin/python -I -c "import sys; sys.path.insert(0, '/usr/local/libexec/binance-backend'); from deploy.binance_backend_deploy_runner import main; raise SystemExit(main())"
SH
chmod 0755 /usr/local/sbin/binance-backend-deploy
chown root:root /usr/local/sbin/binance-backend-deploy

cat > /usr/local/sbin/binance-paper-api-set-password <<'SH'
#!/bin/sh
exec /opt/binance-ai-trader-v2/.venv/bin/python -I /usr/local/libexec/binance-backend/set_paper_api_password.py
SH
chmod 0755 /usr/local/sbin/binance-paper-api-set-password
chown root:root /usr/local/sbin/binance-paper-api-set-password

install -o root -g root -m 0644 "$ROOT/deploy/systemd/binance-backend-deploy.service" /etc/systemd/system/binance-backend-deploy.service
install -o root -g root -m 0644 "$ROOT/deploy/systemd/binance-backend-deploy.path" /etc/systemd/system/binance-backend-deploy.path
systemd-analyze verify /etc/systemd/system/binance-backend-deploy.service /etc/systemd/system/binance-backend-deploy.path
systemctl daemon-reload
systemctl enable --now binance-backend-deploy.path
systemctl is-active --quiet binance-backend-deploy.path

echo "PAPER_API_BACKEND_DEPLOY_CHANNEL_READY"
echo "Dedicated SSH account: $ACCOUNT"
echo "Signing key ID: $KEY_ID"
echo "The Paper API was not restarted; Caddy, sudoers, existing deploy accounts, and SQLite files were not changed."
