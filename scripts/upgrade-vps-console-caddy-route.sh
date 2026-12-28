#!/usr/bin/env bash
# One-time, narrowly scoped upgrade for the existing vps-deploy forced-command receiver.
# Run as root with the two reviewed source files from the merged protected main branch.
set -Eeuo pipefail
umask 077

readonly ACCOUNT="vps-deploy"
readonly LIBEXEC="/usr/local/libexec"
readonly RECEIVER="${LIBEXEC}/binance_console_receiver.py"
readonly HELPER="${LIBEXEC}/binance_console_caddy_route.py"
readonly WRAPPER="/usr/local/sbin/binance-console-caddy-route"
readonly SUDOERS="/etc/sudoers.d/vps-deploy-console-caddy"
readonly EXPECTED_HELPER_BLOB="29b444790c7c66297671d33f3400d381eb810cea"
readonly EXPECTED_RECEIVER_BLOB="b986238cd4463ea790e9fed4c4cd20bb983246b6"

if [[ $# -ne 2 || $EUID -ne 0 ]]; then
  echo "Usage: sudo bash upgrade-vps-console-caddy-route.sh <caddy-route-helper.py> <console-receiver.py>" >&2
  exit 2
fi
readonly HELPER_SOURCE="$1"
readonly RECEIVER_SOURCE="$2"

for path in "$LIBEXEC" "$RECEIVER" "/usr/local/sbin" "/etc/sudoers.d"; do
  [[ -e "$path" && ! -L "$path" ]] || { echo "Required path missing or symlinked: $path" >&2; exit 1; }
done
[[ -d "$LIBEXEC" && "$(stat -c '%U:%G:%a' "$LIBEXEC")" == "root:root:755" ]] || { echo "Unsafe libexec directory." >&2; exit 1; }
[[ -f "$RECEIVER" && "$(stat -c '%U:%G:%a' "$RECEIVER")" == "root:root:755" ]] || { echo "Existing receiver ownership or mode differs; refusing upgrade." >&2; exit 1; }
[[ -f "$HELPER_SOURCE" && ! -L "$HELPER_SOURCE" && -f "$RECEIVER_SOURCE" && ! -L "$RECEIVER_SOURCE" ]] || { echo "Source files must be regular non-symlink files." >&2; exit 1; }
getent passwd "$ACCOUNT" >/dev/null || { echo "Dedicated deploy account is missing." >&2; exit 1; }
if id -nG "$ACCOUNT" | grep -Eq '(^|[[:space:]])(sudo|wheel|caddy|systemd-journal)([[:space:]]|$)'; then
  echo "Unexpected privileged group membership." >&2
  exit 1
fi
for path in "$HELPER" "$WRAPPER" "$SUDOERS" "${RECEIVER}.new" "${RECEIVER}.rollback"; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "Refusing to overwrite existing path: $path" >&2; exit 1; }
done

stage_dir="$(mktemp -d /run/binance-console-caddy-upgrade.XXXXXX)"
chmod 0700 "$stage_dir"
helper_tmp="${stage_dir}/helper.py"
receiver_tmp="${stage_dir}/receiver.py"
wrapper_tmp="${stage_dir}/wrapper"
sudoers_tmp="${stage_dir}/sudoers"
backup="${RECEIVER}.pre-caddy-route.$(date -u +%Y%m%dT%H%M%SZ).bak"
installed=0
cleanup() {
  rc=$?
  rm -f "${RECEIVER}.new" "${RECEIVER}.rollback"
  if [[ $rc -ne 0 && $installed -eq 1 ]]; then
    if [[ -f "$backup" ]]; then
      install -o root -g root -m 0755 "$backup" "${RECEIVER}.rollback"
      mv -fT "${RECEIVER}.rollback" "$RECEIVER"
    fi
    rm -f "$HELPER" "$WRAPPER" "$SUDOERS"
    echo "CONSOLE_CADDY_UPGRADE_ROLLBACK_ATTEMPTED" >&2
  fi
  rm -rf -- "$stage_dir"
  exit "$rc"
}
trap cleanup EXIT

# Copy once into a root-owned staging directory, then hash and compile those exact bytes.
install -o root -g root -m 0600 "$HELPER_SOURCE" "$helper_tmp"
install -o root -g root -m 0600 "$RECEIVER_SOURCE" "$receiver_tmp"
git_blob_sha() {
  python3 -I -S -c 'import hashlib,pathlib,sys; b=pathlib.Path(sys.argv[1]).read_bytes(); print(hashlib.sha1(b"blob "+str(len(b)).encode()+b"\0"+b).hexdigest())' "$1"
}
[[ "$(git_blob_sha "$helper_tmp")" == "$EXPECTED_HELPER_BLOB" ]] || { echo "Caddy helper does not match the reviewed repository blob." >&2; exit 1; }
[[ "$(git_blob_sha "$receiver_tmp")" == "$EXPECTED_RECEIVER_BLOB" ]] || { echo "Receiver does not match the reviewed repository blob." >&2; exit 1; }
python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"),str(p),"exec")' "$helper_tmp"
python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"),str(p),"exec")' "$receiver_tmp"

printf '%s\n' '#!/bin/sh' 'exec /usr/bin/python3 -I -S /usr/local/libexec/binance_console_caddy_route.py' > "$wrapper_tmp"
printf '%s ALL=(root) NOPASSWD: %s ""\n' "$ACCOUNT" "$WRAPPER" > "$sudoers_tmp"
chmod 0440 "$sudoers_tmp"
visudo -cf "$sudoers_tmp" >/dev/null
[[ ! -e "$backup" && ! -L "$backup" ]] || { echo "Backup path already exists; refusing overwrite." >&2; exit 1; }
install -o root -g root -m 0600 "$RECEIVER" "$backup"
installed=1
install -o root -g root -m 0755 "$helper_tmp" "$HELPER"
install -o root -g root -m 0755 "$wrapper_tmp" "$WRAPPER"
install -o root -g root -m 0440 "$sudoers_tmp" "$SUDOERS"
install -o root -g root -m 0755 "$receiver_tmp" "${RECEIVER}.new"
mv -fT "${RECEIVER}.new" "$RECEIVER"
visudo -cf "$SUDOERS" >/dev/null
sudo_listing="$(sudo -l -U "$ACCOUNT" 2>/dev/null)"
grep -F "$WRAPPER" <<< "$sudo_listing" >/dev/null || { echo "Exact Caddy wrapper sudo rule is missing." >&2; exit 1; }
if grep -Eq '(^|[[:space:]])ALL([[:space:]]|$)' <<< "$sudo_listing"; then
  echo "Unexpected broad sudo permission detected." >&2
  exit 1
fi
[[ "$(stat -c '%U:%G:%a' "$HELPER")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$WRAPPER")" == "root:root:755" ]]
[[ "$(stat -c '%U:%G:%a' "$RECEIVER")" == "root:root:755" ]]
installed=0
trap - EXIT
rm -rf -- "$stage_dir"
echo "CONSOLE_CADDY_ROUTE_UPGRADE_INSTALLED"
echo "No Caddy configuration was changed or reloaded. Run the protected /update-console-caddy-route workflow only after this installation is reviewed."
