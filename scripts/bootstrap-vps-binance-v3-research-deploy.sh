#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

if [[ "$#" -ne 2 || "$EUID" -ne 0 ]]; then
  echo "用法：sudo $0 /path/to/v3-release-ed25519.pub /path/to/v3-deploy-ssh.pub" >&2
  exit 2
fi

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SIGNING_KEY="$1"
SSH_KEY="$2"
RECEIVER_SOURCE="$ROOT/scripts/binance_v3_research_receiver.py"
INSTALLER_SOURCE="$ROOT/deploy/binance_v3_research_installer.py"
UNIT_SOURCE="$ROOT/deploy/systemd/binance-v3-research.service"

# Filled with reviewed Git blob IDs before this bootstrap is merged.
EXPECTED_RECEIVER_GIT_BLOB="58533c54eda9cfcb913d431e4592e91e658a0632"
EXPECTED_INSTALLER_GIT_BLOB="01e4719971e0c13211e19439776c3b8cca5e0229"
EXPECTED_UNIT_GIT_BLOB="fc7108008d96a976fe6024bacef6a21cba01d269"

for file in "$SIGNING_KEY" "$SSH_KEY" "$RECEIVER_SOURCE" "$INSTALLER_SOURCE" "$UNIT_SOURCE"; do
  [[ -f "$file" && ! -L "$file" ]] || { echo "V3部署文件缺失或不是普通文件。" >&2; exit 1; }
done

git_blob_sha() {
  python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())'
}
[[ "$(git_blob_sha < "$RECEIVER_SOURCE")" == "$EXPECTED_RECEIVER_GIT_BLOB" ]] || { echo "V3 receiver Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$INSTALLER_SOURCE")" == "$EXPECTED_INSTALLER_GIT_BLOB" ]] || { echo "V3 installer Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$UNIT_SOURCE")" == "$EXPECTED_UNIT_GIT_BLOB" ]] || { echo "V3 systemd unit Git blob校验失败。" >&2; exit 1; }

openssl pkey -pubin -in "$SIGNING_KEY" -noout >/dev/null
openssl pkey -pubin -in "$SIGNING_KEY" -text -noout | grep -q ED25519 || { echo "V3签名公钥必须为Ed25519。" >&2; exit 1; }
[[ "$(wc -l < "$SSH_KEY")" -eq 1 && "$(awk 'NR == 1 { print $1 }' "$SSH_KEY")" == "ssh-ed25519" ]] || { echo "SSH公钥必须恰好是一行ssh-ed25519公钥。" >&2; exit 1; }
ssh-keygen -lf "$SSH_KEY" >/dev/null

# Require the CoinGecko Demo key to be provisioned out-of-band. Never print it.
ENV_FILE="/etc/binance-v3-research.env"
[[ -f "$ENV_FILE" && ! -L "$ENV_FILE" ]] || { echo "请先通过安全方式配置 $ENV_FILE；不接受把API key写入仓库或命令参数。" >&2; exit 1; }
python3 - "$ENV_FILE" <<'PY'
import os, re, stat, sys
p=sys.argv[1]
s=os.lstat(p)
if not stat.S_ISREG(s.st_mode) or s.st_uid != 0 or s.st_gid != 0 or stat.S_IMODE(s.st_mode) != 0o640:
    raise SystemExit("V3 environment file ownership/mode rejected")
with open(p, encoding="utf-8") as f:
    lines=f.read().splitlines()
entries=[x for x in lines if x.strip() and not x.lstrip().startswith("#")]
values=[x.split("=",1)[1].strip() for x in entries if x.startswith("COINGECKO_DEMO_API_KEY=")]
if len(entries) != 1 or len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", values[0]):
    raise SystemExit("CoinGecko Demo API key missing or malformed")
PY

for user in binance-v3-research binance-v3-deploy; do
  if id "$user" >/dev/null 2>&1; then echo "发现预存V3用户 $user；拒绝覆盖。" >&2; exit 1; fi
done
for group in binance-v3-research binance-v3-deploy; do
  if getent group "$group" >/dev/null; then echo "发现预存V3组 $group；拒绝覆盖。" >&2; exit 1; fi
done
for path in /opt/binance-v3-research /var/lib/binance-v3-research /var/lib/binance-v3-deploy /etc/binance-v3-research-deploy /etc/systemd/system/binance-v3-research.service /etc/sudoers.d/binance-v3-research-deploy /usr/local/libexec/binance_v3_research_receiver.py /usr/local/sbin/binance-v3-research-install; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "发现预存V3部署组件 $path；拒绝覆盖。" >&2; exit 1; }
done
[[ -d /usr/local/libexec && ! -L /usr/local/libexec ]] || { echo "/usr/local/libexec目录不存在或不安全。" >&2; exit 1; }
[[ -x /usr/bin/openssl && -x /usr/bin/systemctl && -x /usr/sbin/visudo ]] || { echo "缺少系统工具。" >&2; exit 1; }
python3 -c 'import websocket; assert websocket.__version__ == "1.9.2"' || { echo "V3运行需要系统Python安装websocket-client==1.9.2；拒绝在缺少依赖时部署。" >&2; exit 1; }

SUDOERS_TMP="$(mktemp /run/binance-v3-deploy-sudoers.XXXXXX)"
printf '%s\n' 'binance-v3-deploy ALL=(root) NOPASSWD: /usr/local/sbin/binance-v3-research-install ""' > "$SUDOERS_TMP"
chown root:root "$SUDOERS_TMP"
chmod 0440 "$SUDOERS_TMP"
visudo -cf "$SUDOERS_TMP" >/dev/null

GROUP_SERVICE=0
GROUP_DEPLOY=0
USER_SERVICE=0
USER_DEPLOY=0
BOOTSTRAP_COMPLETE=0
cleanup() {
  local result=$?
  if [[ "$BOOTSTRAP_COMPLETE" != "1" ]]; then
    chown root:root "$ENV_FILE" 2>/dev/null || true
    rm -f /etc/sudoers.d/binance-v3-research-deploy /usr/local/libexec/binance_v3_research_receiver.py /usr/local/sbin/binance-v3-research-install /etc/binance-v3-research-deploy/release-ed25519.pub /etc/systemd/system/binance-v3-research.service || true\n    rm -f /etc/systemd/system/multi-user.target.wants/binance-v3-research.service /var/lib/binance-v3-deploy/state/last-run-id || true
    rmdir /var/lib/binance-v3-deploy/state /var/lib/binance-v3-deploy/incoming /var/lib/binance-v3-deploy /var/lib/binance-v3-research /opt/binance-v3-research/backend /opt/binance-v3-research /etc/binance-v3-research-deploy 2>/dev/null || true
    [[ "$USER_DEPLOY" != "1" ]] || userdel --remove binance-v3-deploy >/dev/null 2>&1 || true
    [[ "$USER_SERVICE" != "1" ]] || userdel binance-v3-research >/dev/null 2>&1 || true
    [[ "$GROUP_DEPLOY" != "1" ]] || groupdel binance-v3-deploy >/dev/null 2>&1 || true
    [[ "$GROUP_SERVICE" != "1" ]] || groupdel binance-v3-research >/dev/null 2>&1 || true
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  rm -f "$SUDOERS_TMP"
  return "$result"
}
trap cleanup EXIT

groupadd --system binance-v3-research
GROUP_SERVICE=1
chgrp binance-v3-research "$ENV_FILE"\nchmod 0640 "$ENV_FILE"
groupadd --system binance-v3-deploy
GROUP_DEPLOY=1
useradd --system --gid binance-v3-research --home-dir /nonexistent --shell /usr/sbin/nologin binance-v3-research
USER_SERVICE=1
useradd --system --gid binance-v3-deploy --home-dir /var/lib/binance-v3-deploy --create-home --shell /bin/bash binance-v3-deploy
USER_DEPLOY=1
passwd -l binance-v3-deploy >/dev/null

install -d -o root -g binance-v3-research -m 0750 /opt/binance-v3-research
install -d -o root -g binance-v3-research -m 0750 /opt/binance-v3-research/backend
install -d -o binance-v3-research -g binance-v3-research -m 0700 /var/lib/binance-v3-research
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/incoming
install -d -o root -g root -m 0700 /var/lib/binance-v3-deploy/state
printf '0\n' > /var/lib/binance-v3-deploy/state/last-run-id
chown root:root /var/lib/binance-v3-deploy/state/last-run-id
chmod 0600 /var/lib/binance-v3-deploy/state/last-run-id
install -d -o root -g root -m 0755 /etc/binance-v3-research-deploy
install -o root -g root -m 0644 "$SIGNING_KEY" /etc/binance-v3-research-deploy/release-ed25519.pub
install -o root -g root -m 0755 "$RECEIVER_SOURCE" /usr/local/libexec/binance_v3_research_receiver.py
install -o root -g root -m 0755 "$INSTALLER_SOURCE" /usr/local/sbin/binance-v3-research-install
install -o root -g root -m 0644 "$UNIT_SOURCE" /etc/systemd/system/binance-v3-research.service
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/.ssh
{
  printf 'command="/usr/bin/python3 /usr/local/libexec/binance_v3_research_receiver.py",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding '
  cat "$SSH_KEY"
} > /var/lib/binance-v3-deploy/.ssh/authorized_keys
chown binance-v3-deploy:binance-v3-deploy /var/lib/binance-v3-deploy/.ssh/authorized_keys
chmod 0600 /var/lib/binance-v3-deploy/.ssh/authorized_keys
install -o root -g root -m 0440 "$SUDOERS_TMP" /etc/sudoers.d/binance-v3-research-deploy
visudo -cf /etc/sudoers.d/binance-v3-research-deploy >/dev/null
systemctl daemon-reload
systemctl enable binance-v3-research.service

BOOTSTRAP_COMPLETE=1
echo "BINANCE_V3_RESEARCH_BOOTSTRAP_OK"
echo "V3服务已配置为独立单元，但尚未启动；尚未修改V2.2、PaperHarbor、Caddy、sshd_config、全局sudoers或交易配置。"
