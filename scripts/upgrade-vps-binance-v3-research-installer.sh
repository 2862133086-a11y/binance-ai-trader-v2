#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ "$#" -ne 0 || "$EUID" -ne 0 ]]; then
  echo "用法：sudo $0" >&2
  exit 2
fi

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$ROOT/deploy/binance_v3_research_installer.py"
TARGET="/usr/local/sbin/binance-v3-research-install"
BACKUP="${TARGET}.before-pr414-upgrade-20261230"
EXPECTED_NEW_INSTALLER_GIT_BLOB="f8d7d320b254021728adc9cee8d273ce34271001"
ALLOWED_OLD_INSTALLER_GIT_BLOBS=(
  "65883e4f001f641998b07657f87bbcbedbd5f42b"
  "befffcc0b91f95c6bd1b909fc7434cd6d168da48"
  "605afbe34c7ae5aaf1f2feaa7df677c14a36b54e"
  "34f7b93ce3f95be2a5976b4a33b3598367d4c27f"
  "31a48ff646be1533abfbecdd20e2f98f8481f744"
  "b41ec7665072e6dee24fc3223c6d1e98a75c48f4"
  "61a7752cd391096d57b1f02018fcb0796d1aea49"
  "1d40797759704ac8ae6b1e2681ff319ec1ee0430"
  "f6610e281d72746bb962f2c6d02808bc37762dec"
  "af713f66b738fa4487e22b0cbec08a491e9835e5"
  "556cbc6faa25857e486a06f066f54afdb4c34fcd"
  "050b928e05a4667996e382e7b4abccbc7fd92b18"
  "4d0e570f86a41ed4cea377330359c5c296db2323"
)

[[ -f "$SOURCE" && ! -L "$SOURCE" ]] || { echo "新版V3安装器源文件缺失或不安全。" >&2; exit 1; }
[[ -f "$TARGET" && ! -L "$TARGET" ]] || { echo "VPS现有V3安装器缺失或不是普通文件。" >&2; exit 1; }
[[ ! -e "$BACKUP" && ! -L "$BACKUP" ]] || { echo "安装器备份已存在；拒绝覆盖。" >&2; exit 1; }

read -r target_uid target_gid target_mode target_links < <(stat -c '%u %g %a %h' "$TARGET")
[[ "$target_uid" == "0" && "$target_gid" == "0" && "$target_mode" == "755" && "$target_links" == "1" ]] || {
  echo "VPS现有V3安装器owner/mode/link不符合预期；拒绝替换。" >&2; exit 1;
}

git_blob_sha() {
  python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())'
}
source_sha="$(git_blob_sha < "$SOURCE")"
[[ "$source_sha" == "$EXPECTED_NEW_INSTALLER_GIT_BLOB" ]] || {
  echo "新版V3安装器Git blob校验失败。" >&2; exit 1;
}
target_sha="$(git_blob_sha < "$TARGET")"
allowed=0
for expected in "${ALLOWED_OLD_INSTALLER_GIT_BLOBS[@]}"; do
  [[ "$target_sha" == "$expected" ]] && allowed=1
done
[[ "$allowed" == "1" ]] || {
  echo "VPS现有安装器不属于已审查的旧版本；拒绝替换。" >&2; exit 1;
}

# Preserve the exact old installer before the atomic replacement.
cp -a -- "$TARGET" "$BACKUP"
[[ "$(git_blob_sha < "$BACKUP")" == "$target_sha" ]] || {
  echo "旧版安装器备份校验失败；拒绝继续。" >&2; exit 1;
}
temporary="$(mktemp "${TARGET}.new.XXXXXX")"
cleanup() { rm -f -- "${temporary:-}"; }
trap cleanup EXIT
install -o root -g root -m 0755 "$SOURCE" "$temporary"
[[ "$(git_blob_sha < "$temporary")" == "$EXPECTED_NEW_INSTALLER_GIT_BLOB" ]] || {
  echo "临时安装器校验失败；旧安装器保持不变。" >&2; exit 1;
}
python3 - "$temporary" "$TARGET" <<'PY'
import os,sys
source,target=sys.argv[1:]
fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW)
try:
    os.fsync(fd)
finally:
    os.close(fd)
os.replace(source,target)
directory=os.open(os.path.dirname(target),os.O_RDONLY|os.O_DIRECTORY)
try:
    os.fsync(directory)
finally:
    os.close(directory)
PY
[[ "$(git_blob_sha < "$TARGET")" == "$EXPECTED_NEW_INSTALLER_GIT_BLOB" ]]
echo "BINANCE_V3_INSTALLER_UPGRADE_OK"
echo "新版签名安装器已原子替换；旧版备份保留在 $BACKUP。未启动或重启任何服务。"
