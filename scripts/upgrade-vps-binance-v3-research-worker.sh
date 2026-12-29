#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
if [[ "$#" -ne 0 || "$EUID" -ne 0 ]]; then echo "Usage: sudo $0" >&2; exit 2; fi
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/scripts/binance_v3_research_install_worker.py"
TARGET="/usr/local/libexec/binance_v3_research_install_worker.py"
BACKUP="${TARGET}.before-diagnostic-preservation"
EXPECTED_NEW_WORKER_GIT_BLOB="0facda0d5fa56d55d2e291fb4c885848c1aa9f4b"
ALLOWED_OLD_WORKER_GIT_BLOBS=("8e269ac889b29b6f2753ce138b68d1df7ae6b9c6")
[[ -f "$SOURCE" && ! -L "$SOURCE" && -f "$TARGET" && ! -L "$TARGET" ]] || { echo "V3 Worker source or target missing/unsafe." >&2; exit 1; }
[[ ! -e "$BACKUP" && ! -L "$BACKUP" ]] || { echo "Worker backup already exists; refusing overwrite." >&2; exit 1; }
read -r uid gid mode links < <(stat -c '%u %g %a %h' "$TARGET")
[[ "$uid" == 0 && "$gid" == 0 && "$mode" == 755 && "$links" == 1 ]] || { echo "Existing Worker metadata rejected." >&2; exit 1; }
git_blob_sha(){ python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\\0"+d).hexdigest())'; }
[[ "$(git_blob_sha < "$SOURCE")" == "$EXPECTED_NEW_WORKER_GIT_BLOB" ]] || { echo "New Worker Git blob check failed." >&2; exit 1; }
old_sha="$(git_blob_sha < "$TARGET")"; allowed=0
for expected in "${ALLOWED_OLD_WORKER_GIT_BLOBS[@]}"; do [[ "$old_sha" == "$expected" ]] && allowed=1; done
[[ "$allowed" == 1 ]] || { echo "Existing Worker is not an audited version; refusing replacement." >&2; exit 1; }
cp -a "$TARGET" "$BACKUP"
[[ "$(git_blob_sha < "$BACKUP")" == "$old_sha" ]] || { echo "Worker backup verification failed." >&2; exit 1; }
tmp="$(mktemp "${TARGET}.new.XXXXXX")"; trap 'rm -f -- "${tmp:-}"' EXIT
install -o root -g root -m 0755 "$SOURCE" "$tmp"
[[ "$(git_blob_sha < "$tmp")" == "$EXPECTED_NEW_WORKER_GIT_BLOB" ]] || { echo "Temporary Worker verification failed." >&2; exit 1; }
python3 - "$tmp" "$TARGET" <<'PY'
import os,sys
src,dst=sys.argv[1:]
fd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW)
try: os.fsync(fd)
finally: os.close(fd)
os.replace(src,dst)
fd=os.open(os.path.dirname(dst),os.O_RDONLY|os.O_DIRECTORY)
try: os.fsync(fd)
finally: os.close(fd)
PY
[[ "$(git_blob_sha < "$TARGET")" == "$EXPECTED_NEW_WORKER_GIT_BLOB" ]]
echo "BINANCE_V3_WORKER_UPGRADE_OK"
echo "Worker atomically replaced; backup retained at $BACKUP. No services started or restarted."
