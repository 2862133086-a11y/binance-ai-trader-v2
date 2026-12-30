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
WORKER_SOURCE="$ROOT/scripts/binance_v3_research_install_worker.py"
INSTALLER_SOURCE="$ROOT/deploy/binance_v3_research_installer.py"
UNIT_SOURCE="$ROOT/deploy/systemd/binance-v3-research.service"
WORKER_UNIT_SOURCE="$ROOT/deploy/systemd/binance-v3-research-install-worker.service"
PATH_UNIT_SOURCE="$ROOT/deploy/systemd/binance-v3-research-install.path"

# Exact reviewed Git blob IDs: bootstrap refuses locally modified deployment code.
EXPECTED_RECEIVER_GIT_BLOB="e6d689ddef62bc283074e5e018c1c56d0a038fbb"
EXPECTED_WORKER_GIT_BLOB="0facda0d5fa56d55d2e291fb4c885848c1aa9f4b"
EXPECTED_INSTALLER_GIT_BLOB="4d0e570f86a41ed4cea377330359c5c296db2323"
EXPECTED_UNIT_GIT_BLOB="89e49c51bfb2014e8c66a29618dcd1618f373116"
EXPECTED_WORKER_UNIT_GIT_BLOB="36d9293483acc86fa6c3906c3d715f5ff8086b38"
EXPECTED_PATH_UNIT_GIT_BLOB="9ea482be0958a314501b02e139a5eb82c5361b96"

for file in "$SIGNING_KEY" "$SSH_KEY" "$RECEIVER_SOURCE" "$WORKER_SOURCE" "$INSTALLER_SOURCE" "$UNIT_SOURCE" "$WORKER_UNIT_SOURCE" "$PATH_UNIT_SOURCE"; do
  [[ -f "$file" && ! -L "$file" ]] || { echo "V3部署文件缺失或不是普通文件。" >&2; exit 1; }
done

git_blob_sha() {
  python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())'
}
[[ "$(git_blob_sha < "$RECEIVER_SOURCE")" == "$EXPECTED_RECEIVER_GIT_BLOB" ]] || { echo "V3 receiver Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$WORKER_SOURCE")" == "$EXPECTED_WORKER_GIT_BLOB" ]] || { echo "V3 worker Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$INSTALLER_SOURCE")" == "$EXPECTED_INSTALLER_GIT_BLOB" ]] || { echo "V3 installer Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$UNIT_SOURCE")" == "$EXPECTED_UNIT_GIT_BLOB" ]] || { echo "V3 research unit Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$WORKER_UNIT_SOURCE")" == "$EXPECTED_WORKER_UNIT_GIT_BLOB" ]] || { echo "V3 worker unit Git blob校验失败。" >&2; exit 1; }
[[ "$(git_blob_sha < "$PATH_UNIT_SOURCE")" == "$EXPECTED_PATH_UNIT_GIT_BLOB" ]] || { echo "V3 path unit Git blob校验失败。" >&2; exit 1; }

openssl pkey -pubin -in "$SIGNING_KEY" -noout >/dev/null
openssl pkey -pubin -in "$SIGNING_KEY" -text -noout | grep -q ED25519 || { echo "V3签名公钥必须为Ed25519。" >&2; exit 1; }
[[ "$(wc -l < "$SSH_KEY")" -eq 1 && "$(awk 'NR == 1 { print $1 }' "$SSH_KEY")" == "ssh-ed25519" ]] || { echo "SSH公钥必须恰好是一行ssh-ed25519公钥。" >&2; exit 1; }
ssh-keygen -lf "$SSH_KEY" >/dev/null

# CoinGecko Demo key is provisioned out-of-band and is never printed or copied.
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
for path in \
  /opt/binance-v3-research \
  /var/lib/binance-v3-research \
  /var/lib/binance-v3-deploy \
  /etc/binance-v3-research-deploy \
  /etc/systemd/system/binance-v3-research.service \
  /etc/systemd/system/binance-v3-research-install-worker.service \
  /etc/systemd/system/binance-v3-research-install.path \
  /usr/local/libexec/binance_v3_research_receiver.py \
  /usr/local/libexec/binance_v3_research_install_worker.py \
  /usr/local/sbin/binance-v3-research-install; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "发现预存V3部署组件 $path；拒绝覆盖。" >&2; exit 1; }
done
[[ -d /usr/local/libexec && ! -L /usr/local/libexec ]] || { echo "/usr/local/libexec目录不存在或不安全。" >&2; exit 1; }
[[ -x /usr/bin/openssl && -x /usr/bin/systemctl ]] || { echo "缺少系统工具。" >&2; exit 1; }
python3 -c 'import websocket; assert websocket.__version__ == "1.9.2"' || { echo "V3运行需要系统Python安装websocket-client==1.9.2；拒绝在缺少依赖时部署。" >&2; exit 1; }

GROUP_SERVICE=0
GROUP_DEPLOY=0
USER_SERVICE=0
USER_DEPLOY=0
BOOTSTRAP_COMPLETE=0
cleanup() {
  local result=$?
  if [[ "$BOOTSTRAP_COMPLETE" != "1" ]]; then
    systemctl disable --now binance-v3-research-install.path >/dev/null 2>&1 || true
    chown root:root "$ENV_FILE" 2>/dev/null || true
    rm -f \
      /usr/local/libexec/binance_v3_research_receiver.py \
      /usr/local/libexec/binance_v3_research_install_worker.py \
      /usr/local/sbin/binance-v3-research-install \
      /etc/binance-v3-research-deploy/release-ed25519.pub \
      /etc/systemd/system/binance-v3-research.service \
      /etc/systemd/system/binance-v3-research-install-worker.service \
      /etc/systemd/system/binance-v3-research-install.path \
      /var/lib/binance-v3-deploy/state/last-run-id \
      /var/lib/binance-v3-deploy/incoming/.receiver.lock || true
    rmdir \
      /var/lib/binance-v3-deploy/state \
      /var/lib/binance-v3-deploy/incoming \
      /var/lib/binance-v3-deploy/status \
      /var/lib/binance-v3-deploy \
      /var/lib/binance-v3-research \
      /opt/binance-v3-research/backend \
      /opt/binance-v3-research \
      /etc/binance-v3-research-deploy 2>/dev/null || true
    [[ "$USER_DEPLOY" != "1" ]] || userdel --remove binance-v3-deploy >/dev/null 2>&1 || true
    [[ "$USER_SERVICE" != "1" ]] || userdel binance-v3-research >/dev/null 2>&1 || true
    [[ "$GROUP_DEPLOY" != "1" ]] || groupdel binance-v3-deploy >/dev/null 2>&1 || true
    [[ "$GROUP_SERVICE" != "1" ]] || groupdel binance-v3-research >/dev/null 2>&1 || true
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  return "$result"
}
trap cleanup EXIT

groupadd --system binance-v3-research
GROUP_SERVICE=1
groupadd --system binance-v3-deploy
GROUP_DEPLOY=1
chgrp binance-v3-research "$ENV_FILE"
chmod 0640 "$ENV_FILE"
useradd --system --gid binance-v3-research --home-dir /nonexistent --shell /usr/sbin/nologin binance-v3-research
USER_SERVICE=1
useradd --system --gid binance-v3-deploy --home-dir /var/lib/binance-v3-deploy --create-home --shell /bin/bash binance-v3-deploy
USER_DEPLOY=1
# Root owns the home directory so the deploy account cannot replace incoming/status paths.
chown root:root /var/lib/binance-v3-deploy
chmod 0711 /var/lib/binance-v3-deploy
passwd -l binance-v3-deploy >/dev/null

install -d -o root -g binance-v3-research -m 0750 /opt/binance-v3-research
install -d -o root -g binance-v3-research -m 0750 /opt/binance-v3-research/backend
install -d -o binance-v3-research -g binance-v3-research -m 0700 /var/lib/binance-v3-research
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/incoming
install -o binance-v3-deploy -g binance-v3-deploy -m 0600 /dev/null /var/lib/binance-v3-deploy/incoming/.receiver.lock
install -d -o root -g binance-v3-deploy -m 0750 /var/lib/binance-v3-deploy/status
install -d -o root -g root -m 0700 /var/lib/binance-v3-deploy/state
printf '0\n' > /var/lib/binance-v3-deploy/state/last-run-id
chown root:root /var/lib/binance-v3-deploy/state/last-run-id
chmod 0600 /var/lib/binance-v3-deploy/state/last-run-id
install -d -o root -g root -m 0755 /etc/binance-v3-research-deploy
install -o root -g root -m 0644 "$SIGNING_KEY" /etc/binance-v3-research-deploy/release-ed25519.pub
install -o root -g root -m 0755 "$RECEIVER_SOURCE" /usr/local/libexec/binance_v3_research_receiver.py
install -o root -g root -m 0755 "$WORKER_SOURCE" /usr/local/libexec/binance_v3_research_install_worker.py
install -o root -g root -m 0755 "$INSTALLER_SOURCE" /usr/local/sbin/binance-v3-research-install
install -o root -g root -m 0644 "$UNIT_SOURCE" /etc/systemd/system/binance-v3-research.service
install -o root -g root -m 0644 "$WORKER_UNIT_SOURCE" /etc/systemd/system/binance-v3-research-install-worker.service
install -o root -g root -m 0644 "$PATH_UNIT_SOURCE" /etc/systemd/system/binance-v3-research-install.path
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/.ssh
{
  printf 'command="/usr/bin/python3 /usr/local/libexec/binance_v3_research_receiver.py",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding '
  cat "$SSH_KEY"
} > /var/lib/binance-v3-deploy/.ssh/authorized_keys
chown binance-v3-deploy:binance-v3-deploy /var/lib/binance-v3-deploy/.ssh/authorized_keys
chmod 0600 /var/lib/binance-v3-deploy/.ssh/authorized_keys

systemctl daemon-reload
# Enable only the fixed request watcher; the V3 research collector stays disabled.
systemctl enable --now binance-v3-research-install.path

BOOTSTRAP_COMPLETE=1
echo "BINANCE_V3_RESEARCH_BOOTSTRAP_OK"
echo "固定root安装worker已由systemd path监听；V3采集服务仍保持disabled，尚未安装或启动V3研究代码。"
