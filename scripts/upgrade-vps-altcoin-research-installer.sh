#!/usr/bin/env bash
# Upgrade only the pinned altcoin research root installer after the v2 allowlist change.
set -Eeuo pipefail
umask 077

if [[ "$#" -ne 1 || "$EUID" -ne 0 ]]; then
  echo "用法：sudo $0 /path/to/binance_altcoin_research_installer.py" >&2
  exit 2
fi

SOURCE="$1"
INSTALLER="/usr/local/sbin/binance-altcoin-research-install"
RECEIVER="/usr/local/libexec/binance_altcoin_research_receiver.py"
SUDOERS="/etc/sudoers.d/altcoin-research-deploy"
INCOMING="/var/lib/binance-altcoin-deploy/incoming"
STATE="/var/lib/binance-altcoin-deploy/state"
PUBLIC_KEY="/etc/binance-altcoin-deploy/release-ed25519.pub"
SERVICE="binance-altcoin-research.service"

# The pre-v2 installer shipped by the original bootstrap accepted 13 files.
EXPECTED_OLD_GIT_BLOB="f8f3508165d85adf2211c0b69d0fcf52e44c25db"
EXPECTED_NEW_GIT_BLOB="d319c87ee54d14c27e350008fa95e7f546191f9b"
EXPECTED_RECEIVER_GIT_BLOB="fe882cf49d1e10ea7d03cadff19d70dc685595b3"
EXPECTED_SUDOERS='altcoin-deploy ALL=(root) NOPASSWD: /usr/local/sbin/binance-altcoin-research-install ""'

git_blob_sha() {
  python3 -c 'import hashlib,sys; d=sys.stdin.buffer.read(); print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\\0"+d).hexdigest())' < "$1"
}

safe_root_file() {
  local path="$1" mode="$2"
  [[ -f "$path" && ! -L "$path" ]] || return 1
  [[ "$(stat -c '%u:%g:%h:%a' "$path")" == "0:0:1:$mode" ]]
}

safe_root_dir() {
  local path="$1" mode="$2"
  [[ -d "$path" && ! -L "$path" ]] || return 1
  [[ "$(stat -c '%u:%g:%a' "$path")" == "0:0:$mode" ]]
}

[[ -f "$SOURCE" && ! -L "$SOURCE" ]] || { echo "新版安装器源码不是普通文件。" >&2; exit 1; }
[[ "$(git_blob_sha "$SOURCE")" == "$EXPECTED_NEW_GIT_BLOB" ]] || { echo "新版安装器 Git blob 校验失败；拒绝安装非固定版本。" >&2; exit 1; }
safe_root_dir /usr/local/sbin 755 || { echo "/usr/local/sbin 所有权或权限不安全。" >&2; exit 1; }
safe_root_dir /usr/local/libexec 755 || { echo "/usr/local/libexec 所有权或权限不安全。" >&2; exit 1; }
safe_root_file "$RECEIVER" 755 || { echo "受限接收器文件元数据不安全。" >&2; exit 1; }
[[ "$(git_blob_sha "$RECEIVER")" == "$EXPECTED_RECEIVER_GIT_BLOB" ]] || { echo "受限接收器版本不匹配；拒绝升级。" >&2; exit 1; }
safe_root_file "$SUDOERS" 440 || { echo "专用 sudoers 文件元数据不安全。" >&2; exit 1; }
[[ "$(cat "$SUDOERS")" == "$EXPECTED_SUDOERS" ]] || { echo "专用 sudoers 规则不匹配；拒绝升级。" >&2; exit 1; }
visudo -cf "$SUDOERS" >/dev/null
safe_root_dir /var/lib/binance-altcoin-deploy 755 || { echo "部署状态根目录不安全。" >&2; exit 1; }
[[ -d "$INCOMING" && ! -L "$INCOMING" && "$(stat -c '%U:%G:%a' "$INCOMING")" == "altcoin-deploy:altcoin-deploy:700" ]] || { echo "incoming 目录不安全。" >&2; exit 1; }
safe_root_dir "$STATE" 700 || { echo "部署 state 目录不安全。" >&2; exit 1; }
safe_root_file "$STATE/last-run-id" 600 || { echo "部署 replay 状态文件不安全。" >&2; exit 1; }
safe_root_file "$PUBLIC_KEY" 644 || { echo "发布公钥文件不安全。" >&2; exit 1; }
id binance-altcoin-research >/dev/null 2>&1 || { echo "研究服务账户不存在。" >&2; exit 1; }
getent group binance-altcoin-research >/dev/null || { echo "研究服务组不存在。" >&2; exit 1; }
systemctl is-active --quiet "$SERVICE" || { echo "研究服务必须处于 active；拒绝升级。" >&2; exit 1; }

if safe_root_file "$INSTALLER" 755; then
  CURRENT_GIT_BLOB="$(git_blob_sha "$INSTALLER")"
else
  echo "现有安装器文件元数据不安全。" >&2
  exit 1
fi

if [[ "$CURRENT_GIT_BLOB" == "$EXPECTED_NEW_GIT_BLOB" ]]; then
  echo "ALTCOIN_RESEARCH_INSTALLER_ALREADY_CURRENT"
  exit 0
fi
[[ "$CURRENT_GIT_BLOB" == "$EXPECTED_OLD_GIT_BLOB" ]] || { echo "现有安装器不是已知的13文件旧版本；拒绝覆盖。" >&2; exit 1; }

WORK="$(mktemp -d /usr/local/sbin/.altcoin-installer-upgrade.XXXXXX)"
chmod 0700 "$WORK"
BACKUP="$WORK/installer.previous"
STAGED="$WORK/installer.new"
SWAPPED=0
COMMITTED=0
cleanup() {
  local result=$?
  if [[ "$SWAPPED" == "1" && "$COMMITTED" != "1" && -f "$BACKUP" ]]; then
    mv -fT "$BACKUP" "$INSTALLER" || echo "严重：自动恢复旧安装器失败。" >&2
  fi
  rm -rf -- "$WORK"
  return "$result"
}
trap cleanup EXIT

cp -a -- "$INSTALLER" "$BACKUP"
install -o root -g root -m 0755 "$SOURCE" "$STAGED"
[[ "$(git_blob_sha "$STAGED")" == "$EXPECTED_NEW_GIT_BLOB" ]] || { echo "暂存安装器校验失败。" >&2; exit 1; }
mv -fT "$STAGED" "$INSTALLER"
SWAPPED=1
safe_root_file "$INSTALLER" 755 && [[ "$(git_blob_sha "$INSTALLER")" == "$EXPECTED_NEW_GIT_BLOB" ]] || { echo "安装器替换后校验失败。" >&2; exit 1; }
COMMITTED=1
echo "ALTCOIN_RESEARCH_INSTALLER_UPGRADE_OK"
echo "仅更新了固定版本的研究服务安装器；未重启服务、未改动接收器、sudoers、systemd、Caddy、应用文件或交易配置。"
