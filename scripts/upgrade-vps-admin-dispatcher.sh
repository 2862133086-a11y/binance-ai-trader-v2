#!/usr/bin/env bash
# One-time, checksum-pinned, atomic upgrade of the existing read-only dispatcher.
# Run as root with the dispatcher.py from the reviewed main commit.
set -Eeuo pipefail
umask 077

readonly SOURCE_EXPECTED_SHA256="72411413f11492f38c368b9c6cc230354b22f5b371bb118f3abe1bed0e194812"
readonly TARGET="/usr/local/libexec/vps_admin_dispatcher.py"
readonly BACKUP_ROOT="/var/backups"

if [[ $# -ne 1 ]]; then
  echo "Usage: sudo bash upgrade-vps-admin-dispatcher.sh <dispatcher.py>" >&2
  exit 2
fi
if [[ "$EUID" -ne 0 ]]; then
  echo "Run this script through sudo as root." >&2
  exit 2
fi
readonly SOURCE="$1"
[[ -f "$SOURCE" && ! -L "$SOURCE" ]] || { echo "Source must be a regular non-symlink file." >&2; exit 1; }
[[ -f "$TARGET" && ! -L "$TARGET" ]] || { echo "Existing dispatcher is missing or is not a regular non-symlink file; refusing." >&2; exit 1; }
[[ "$(stat -c '%u:%g:%a' "$TARGET")" == "0:0:755" ]] || { echo "Existing dispatcher ownership/mode is unexpected; refusing." >&2; exit 1; }
[[ -d "$BACKUP_ROOT" && ! -L "$BACKUP_ROOT" && "$(stat -c '%u:%g' "$BACKUP_ROOT")" == "0:0" ]] || { echo "Backup directory is not a root-owned real directory; refusing." >&2; exit 1; }

actual_sha="$(sha256sum "$SOURCE" | awk '{print $1}')"
[[ "$actual_sha" == "$SOURCE_EXPECTED_SHA256" ]] || { echo "Dispatcher checksum mismatch." >&2; exit 1; }
/usr/bin/python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$SOURCE"

backup_dir="$(mktemp -d "$BACKUP_ROOT/vps-admin-dispatcher.XXXXXXXX")"
chmod 0700 "$backup_dir"
cp -a -- "$TARGET" "$backup_dir/dispatcher.py"
[[ "$(sha256sum "$backup_dir/dispatcher.py" | awk '{print $1}')" == "$(sha256sum "$TARGET" | awk '{print $1}')" ]] || { echo "Backup verification failed." >&2; exit 1; }

tmp_target="$(mktemp /usr/local/libexec/.vps_admin_dispatcher.py.XXXXXXXX)"
replaced=0
rollback() {
  rc=$?
  if [[ "$rc" -ne 0 && "$replaced" -eq 1 ]]; then
    restore_tmp="$(mktemp /usr/local/libexec/.vps_admin_dispatcher.restore.XXXXXXXX)"
    install -o root -g root -m 0755 "$backup_dir/dispatcher.py" "$restore_tmp"
    mv -fT -- "$restore_tmp" "$TARGET"
    echo "DISPATCHER_UPGRADE_FAILED_RESTORED" >&2
  fi
  rm -f -- "$tmp_target"
  exit "$rc"
}
trap rollback EXIT

install -o root -g root -m 0755 "$SOURCE" "$tmp_target"
[[ "$(sha256sum "$tmp_target" | awk '{print $1}')" == "$SOURCE_EXPECTED_SHA256" ]]
replaced=1
mv -fT -- "$tmp_target" "$TARGET"
[[ "$(stat -c '%u:%g:%a' "$TARGET")" == "0:0:755" ]]
[[ "$(sha256sum "$TARGET" | awk '{print $1}')" == "$SOURCE_EXPECTED_SHA256" ]]
/usr/bin/python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$TARGET"

trap - EXIT
echo "DISPATCHER_UPGRADE_SUCCESS"
echo "Backup retained at: $backup_dir/dispatcher.py"
