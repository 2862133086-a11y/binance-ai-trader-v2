#!/usr/bin/env bash
# One-time, checksum-pinned, atomic upgrade of the existing read-only dispatcher.
# Run as root with the dispatcher.py from the reviewed main commit.
set -Eeuo pipefail
umask 077

readonly SOURCE_EXPECTED_GIT_BLOB="2b3e48ccd5b15a94f41a191bbc6042447e09f5fd"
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

git_blob_sha() {
  python3 -c 'import hashlib,sys;d=open(sys.argv[1],"rb").read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+bytes([0])+d).hexdigest())' "$1"
}
[[ "$(git_blob_sha "$SOURCE")" == "$SOURCE_EXPECTED_GIT_BLOB" ]] || { echo "Dispatcher Git blob pin mismatch." >&2; exit 1; }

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
[[ "$(git_blob_sha "$tmp_target")" == "$SOURCE_EXPECTED_GIT_BLOB" ]]
replaced=1
mv -fT -- "$tmp_target" "$TARGET"
[[ "$(stat -c '%u:%g:%a' "$TARGET")" == "0:0:755" ]]
[[ "$(git_blob_sha "$TARGET")" == "$SOURCE_EXPECTED_GIT_BLOB" ]]
/usr/bin/python3 -I -S -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); compile(p.read_text(encoding="utf-8"), str(p), "exec")' "$TARGET"

trap - EXIT
echo "DISPATCHER_UPGRADE_SUCCESS"
echo "Backup retained at: $backup_dir/dispatcher.py"
