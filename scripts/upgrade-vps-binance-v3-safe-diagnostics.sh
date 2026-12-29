#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ "$#" -ne 0 || "$EUID" -ne 0 ]]; then
  echo "用法：sudo $0" >&2
  exit 2
fi

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALLER_SOURCE="$ROOT/deploy/binance_v3_research_installer.py"
WORKER_SOURCE="$ROOT/scripts/binance_v3_research_install_worker.py"
INSTALLER_TARGET="/usr/local/sbin/binance-v3-research-install"
WORKER_TARGET="/usr/local/libexec/binance_v3_research_install_worker.py"
INSTALLER_BACKUP="${INSTALLER_TARGET}.before-safe-diagnostics"
WORKER_BACKUP="${WORKER_TARGET}.before-safe-diagnostics"

EXPECTED_INSTALLER_SOURCE="34f7b93ce3f95be2a5976b4a33b3598367d4c27f"
EXPECTED_WORKER_SOURCE="8e269ac889b29b6f2753ce138b68d1df7ae6b9c6"
EXPECTED_INSTALLER_OLD="f8274f056df66da3f7579a505b09f141f3641014"
EXPECTED_WORKER_OLD="72ddcb97e8c745a38b5e36d3c3032d6e54ccba93"

for path in "$INSTALLER_SOURCE" "$WORKER_SOURCE" "$INSTALLER_TARGET" "$WORKER_TARGET"; do
  [[ -f "$path" && ! -L "$path" ]] || { echo "V3诊断升级文件缺失或不是普通文件；拒绝继续。" >&2; exit 1; }
done
for path in "$INSTALLER_BACKUP" "$WORKER_BACKUP"; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "发现已有诊断升级备份 $path；拒绝覆盖。" >&2; exit 1; }
done

git_blob_sha() {
  python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\\0"+d).hexdigest())'
}
[[ "$(git_blob_sha < "$INSTALLER_SOURCE")" == "$EXPECTED_INSTALLER_SOURCE" ]] || { echo "新版V3安装器Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$WORKER_SOURCE")" == "$EXPECTED_WORKER_SOURCE" ]] || { echo "新版V3 Worker Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$INSTALLER_TARGET")" == "$EXPECTED_INSTALLER_OLD" ]] || { echo "VPS现有安装器版本不符合精确升级基线；拒绝替换。" >&2; exit 1; }
[[ "$(git_blob_sha < "$WORKER_TARGET")" == "$EXPECTED_WORKER_OLD" ]] || { echo "VPS现有Worker版本不符合精确升级基线；拒绝替换。" >&2; exit 1; }

for path in "$INSTALLER_TARGET" "$WORKER_TARGET"; do
  read -r uid gid mode links < <(stat -c '%u %g %a %h' "$path")
  [[ "$uid" == "0" && "$gid" == "0" && "$mode" == "755" && "$links" == "1" ]] || {
    echo "VPS组件owner/mode/link不符合预期；拒绝替换。" >&2; exit 1;
  }
done

# Preserve both exact old files before staging either replacement.
cp -a -- "$INSTALLER_TARGET" "$INSTALLER_BACKUP"
cp -a -- "$WORKER_TARGET" "$WORKER_BACKUP"
[[ "$(git_blob_sha < "$INSTALLER_BACKUP")" == "$EXPECTED_INSTALLER_OLD" ]]
[[ "$(git_blob_sha < "$WORKER_BACKUP")" == "$EXPECTED_WORKER_OLD" ]]

INSTALLER_TEMP="$(mktemp "${INSTALLER_TARGET}.new.XXXXXX")"
WORKER_TEMP="$(mktemp "${WORKER_TARGET}.new.XXXXXX")"
cleanup() { rm -f -- "${INSTALLER_TEMP:-}" "${WORKER_TEMP:-}"; }
trap cleanup EXIT
install -o root -g root -m 0755 "$INSTALLER_SOURCE" "$INSTALLER_TEMP"
install -o root -g root -m 0755 "$WORKER_SOURCE" "$WORKER_TEMP"
[[ "$(git_blob_sha < "$INSTALLER_TEMP")" == "$EXPECTED_INSTALLER_SOURCE" ]]
[[ "$(git_blob_sha < "$WORKER_TEMP")" == "$EXPECTED_WORKER_SOURCE" ]]

python3 - "$INSTALLER_TEMP" "$INSTALLER_TARGET" "$INSTALLER_BACKUP" "$WORKER_TEMP" "$WORKER_TARGET" <<'PY'
import os, shutil, sys, tempfile
installer_tmp, installer_target, installer_backup, worker_tmp, worker_target = sys.argv[1:]
def sync_file(path):
    fd=os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try: os.fsync(fd)
    finally: os.close(fd)
def sync_dir(path):
    fd=os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY)
    try: os.fsync(fd)
    finally: os.close(fd)
sync_file(installer_tmp); sync_file(worker_tmp)
os.replace(installer_tmp, installer_target)
sync_dir(installer_target)
try:
    os.replace(worker_tmp, worker_target)
    sync_dir(worker_target)
except Exception:
    fd, rollback = tempfile.mkstemp(prefix=".v3-installer-rollback-", dir=os.path.dirname(installer_target))
    os.close(fd)
    try:
        shutil.copy2(installer_backup, rollback, follow_symlinks=False)
        os.replace(rollback, installer_target)
        sync_dir(installer_target)
    finally:
        try: os.unlink(rollback)
        except FileNotFoundError: pass
    raise
PY

[[ "$(git_blob_sha < "$INSTALLER_TARGET")" == "$EXPECTED_INSTALLER_SOURCE" ]]
[[ "$(git_blob_sha < "$WORKER_TARGET")" == "$EXPECTED_WORKER_SOURCE" ]]
echo "BINANCE_V3_SAFE_DIAGNOSTICS_UPGRADE_OK"
echo "安装器与Worker已原子更新；两份旧版备份均保留。未启动、停止或重启任何服务。"
