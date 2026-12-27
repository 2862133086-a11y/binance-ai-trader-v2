#!/usr/bin/env bash
set -Eeuo pipefail

# Run once as root after creating a dedicated Ed25519 key pair.
# Usage: sudo bash bootstrap_vps_ssh_access.sh /path/to/deploy_key.pub
if [[ "${EUID}" -ne 0 ]]; then
  echo "请使用 sudo 运行。" >&2
  exit 1
fi
if [[ "$#" -ne 1 || ! -f "$1" || -L "$1" ]] || [[ "$(wc -l < "$1")" -ne 1 ]]; then
  echo "用法：$0 /path/to/deploy_key.pub" >&2
  exit 2
fi

PUBLIC_KEY="$(cat -- "$1")"
read -r KEY_TYPE KEY_DATA KEY_COMMENT <<< "$PUBLIC_KEY"
if [[ "$KEY_TYPE" != "ssh-ed25519" || -z "${KEY_DATA:-}" || "$KEY_DATA" =~ [^A-Za-z0-9+/=] ]]; then
  echo "公钥格式无效；只接受单行 Ed25519 公钥。" >&2
  exit 1
fi
if ! ssh-keygen -lf "$1" >/dev/null 2>&1; then
  echo "公钥校验失败。" >&2
  exit 1
fi

DEPLOY_USER="binance-deploy"
DEPLOY_HOME="/var/lib/binance-deploy"
CHECK_SCRIPT="/usr/local/sbin/binance-vps-ssh-check"
SSH_DIR="${DEPLOY_HOME}/.ssh"
AUTH_KEYS="${SSH_DIR}/authorized_keys"

if getent passwd "$DEPLOY_USER" >/dev/null; then
  echo "账户 $DEPLOY_USER 已存在；为避免覆盖现有账户，停止。" >&2
  exit 1
fi
if [[ -e "$CHECK_SCRIPT" || -L "$CHECK_SCRIPT" || -e "$AUTH_KEYS" || -L "$AUTH_KEYS" ]]; then
  echo "检测到现有连接检查文件；拒绝覆盖。" >&2
  exit 1
fi

CHECK_SOURCE="$(dirname -- "$0")/vps_ssh_connectivity_command.sh"\nif [[ ! -f "$CHECK_SOURCE" || -L "$CHECK_SOURCE" ]]; then\n  echo "固定连接检查脚本缺失或不是普通文件。" >&2\n  exit 1\nfi\ninstall -o root -g root -m 0755 "$CHECK_SOURCE" "$CHECK_SCRIPT"
useradd --system --no-create-home --home-dir "$DEPLOY_HOME" --shell /bin/sh "$DEPLOY_USER"
install -d -o root -g root -m 0700 "$DEPLOY_HOME" "$SSH_DIR"
printf 'restrict,command="%s" %s %s %s\n' "$CHECK_SCRIPT" "$KEY_TYPE" "$KEY_DATA" "${KEY_COMMENT:-github-actions-vps-connectivity}" > "$AUTH_KEYS"
chown root:root "$AUTH_KEYS"
chmod 0600 "$AUTH_KEYS"
PASSWORD_HASH="$(openssl rand -base64 48 | openssl passwd -6 -stdin)"
printf '%s:%s\n' "$DEPLOY_USER" "$PASSWORD_HASH" | chpasswd --encrypted
unset PASSWORD_HASH

if ! sshd -t; then
  echo "sshd 配置检查失败；请检查系统 SSH 服务配置。" >&2
  exit 1
fi

echo "已创建仅允许固定连接检查命令的非 root SSH 账户：$DEPLOY_USER"
echo "没有授予 sudo、shell、端口转发或文件写入权限。"
echo "下一步：验证 SSH 主机密钥指纹，再配置 GitHub Environment secrets。"
