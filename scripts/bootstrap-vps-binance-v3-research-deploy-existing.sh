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
FILES=(
  "$ROOT/scripts/binance_v3_research_receiver.py"
  "$ROOT/scripts/binance_v3_research_install_worker.py"
  "$ROOT/deploy/binance_v3_research_installer.py"
  "$ROOT/deploy/systemd/binance-v3-research.service"
  "$ROOT/deploy/systemd/binance-v3-research-install-worker.service"
  "$ROOT/deploy/systemd/binance-v3-research-install.path"
)
EXPECTED=(
  e6d689ddef62bc283074e5e018c1c56d0a038fbb
  72ddcb97e8c745a38b5e36d3c3032d6e54ccba93
  65883e4f001f641998b07657f87bbcbedbd5f42b
  b202cc2dfe61e6235cbdabaea5b996b28f5ea477
  36d9293483acc86fa6c3906c3d715f5ff8086b38
  9ea482be0958a314501b02e139a5eb82c5361b96
)

for file in "$SIGNING_KEY" "$SSH_KEY" "${FILES[@]}"; do
  [[ -f "$file" && ! -L "$file" ]] || { echo "V3部署文件缺失或不安全。" >&2; exit 1; }
done
git_blob_sha() {
  python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())'
}
for i in "${!FILES[@]}"; do
  [[ "$(git_blob_sha < "${FILES[$i]}")" == "${EXPECTED[$i]}" ]] || { echo "V3部署源文件校验失败。" >&2; exit 1; }
done

openssl pkey -pubin -in "$SIGNING_KEY" -noout >/dev/null
openssl pkey -pubin -in "$SIGNING_KEY" -text -noout | grep -q ED25519
[[ "$(wc -l < "$SSH_KEY")" -eq 1 && "$(awk 'NR==1{print $1}' "$SSH_KEY")" == "ssh-ed25519" ]]
ssh-keygen -lf "$SSH_KEY" >/dev/null

# Preserve the already-provisioned research identity, venv, env file and all research data.
id binance-v3-research >/dev/null
getent group binance-v3-research >/dev/null
[[ -d /opt/binance-v3-research && ! -L /opt/binance-v3-research ]]
[[ -d /opt/binance-v3-research/backend && ! -L /opt/binance-v3-research/backend ]]
[[ -d /opt/binance-v3-research/venv && ! -L /opt/binance-v3-research/venv ]]
[[ -x /opt/binance-v3-research/venv/bin/python ]]
[[ -d /var/lib/binance-v3-research && ! -L /var/lib/binance-v3-research ]]
[[ -f /etc/binance-v3-research.env && ! -L /etc/binance-v3-research.env ]]
python3 - <<'PY'
import os,stat
p="/etc/binance-v3-research.env"
s=os.lstat(p)
if not stat.S_ISREG(s.st_mode) or (s.st_uid,s.st_gid,stat.S_IMODE(s.st_mode)) != (0,0,0o640):
    raise SystemExit("V3 env file metadata rejected")
lines=[x for x in open(p,encoding="utf-8").read().splitlines() if x.strip() and not x.lstrip().startswith("#")]
if len(lines)!=1 or not lines[0].startswith("COINGECKO_DEMO_API_KEY=") or len(lines[0].split("=",1)[1].strip())<16:
    raise SystemExit("V3 CoinGecko key missing or malformed")
PY
/opt/binance-v3-research/venv/bin/python -c 'import websocket; assert websocket.__version__ == "1.9.2"'

for path in \
  /var/lib/binance-v3-deploy \
  /etc/binance-v3-research-deploy \
  /etc/systemd/system/binance-v3-research.service \
  /etc/systemd/system/binance-v3-research-install-worker.service \
  /etc/systemd/system/binance-v3-research-install.path \
  /usr/local/libexec/binance_v3_research_receiver.py \
  /usr/local/libexec/binance_v3_research_install_worker.py \
  /usr/local/sbin/binance-v3-research-install; do
  [[ ! -e "$path" && ! -L "$path" ]] || { echo "发现预存部署组件 $path；拒绝覆盖。" >&2; exit 1; }
done
id binance-v3-deploy >/dev/null 2>&1 && { echo "部署账户已存在；拒绝覆盖。" >&2; exit 1; } || true
getent group binance-v3-deploy >/dev/null && { echo "部署组已存在；拒绝覆盖。" >&2; exit 1; } || true

# Roll back only components proven absent above and created by this bootstrap.
rollback_v3_deploy_bootstrap() {
  local rc=$?
  trap - ERR
  if [[ $rc -ne 0 ]]; then
    systemctl disable --now binance-v3-research-install.path >/dev/null 2>&1 || true
    systemctl stop binance-v3-research-install-worker.service >/dev/null 2>&1 || true
    rm -f /etc/systemd/system/binance-v3-research.service
    rm -f /etc/systemd/system/binance-v3-research-install-worker.service
    rm -f /etc/systemd/system/binance-v3-research-install.path
    systemctl daemon-reload >/dev/null 2>&1 || true
    rm -f /usr/local/libexec/binance_v3_research_receiver.py
    rm -f /usr/local/libexec/binance_v3_research_install_worker.py
    rm -f /usr/local/sbin/binance-v3-research-install
    rm -f /etc/binance-v3-research-deploy/release-ed25519.pub
    rmdir /etc/binance-v3-research-deploy 2>/dev/null || true
    if id binance-v3-deploy >/dev/null 2>&1; then
      userdel --remove binance-v3-deploy >/dev/null 2>&1 || true
    fi
    if getent group binance-v3-deploy >/dev/null 2>&1; then
      groupdel binance-v3-deploy >/dev/null 2>&1 || true
    fi
    echo "V3部署通道初始化失败；本次新建组件已尝试回滚，原研究账户、数据、venv和env未触碰。" >&2
  fi
  exit "$rc"
}
trap rollback_v3_deploy_bootstrap ERR

# Stage all destination directories and verify no production/global SSH files are changed.
groupadd --system binance-v3-deploy
useradd --system --gid binance-v3-deploy --home-dir /var/lib/binance-v3-deploy --create-home --shell /bin/bash binance-v3-deploy
passwd -l binance-v3-deploy >/dev/null
chown root:root /var/lib/binance-v3-deploy
chmod 0711 /var/lib/binance-v3-deploy
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/incoming
install -o binance-v3-deploy -g binance-v3-deploy -m 0600 /dev/null /var/lib/binance-v3-deploy/incoming/.receiver.lock
install -d -o root -g binance-v3-deploy -m 0750 /var/lib/binance-v3-deploy/status
install -d -o root -g root -m 0700 /var/lib/binance-v3-deploy/state
printf '0\n' > /var/lib/binance-v3-deploy/state/last-run-id
chmod 0600 /var/lib/binance-v3-deploy/state/last-run-id
install -d -o root -g root -m 0755 /etc/binance-v3-research-deploy
install -o root -g root -m 0644 "$SIGNING_KEY" /etc/binance-v3-research-deploy/release-ed25519.pub
install -o root -g root -m 0755 "${FILES[0]}" /usr/local/libexec/binance_v3_research_receiver.py
install -o root -g root -m 0755 "${FILES[1]}" /usr/local/libexec/binance_v3_research_install_worker.py
install -o root -g root -m 0755 "${FILES[2]}" /usr/local/sbin/binance-v3-research-install

# The service uses the existing isolated venv; do not install system-wide Python packages.
install -o root -g root -m 0644 "${FILES[3]}" /etc/systemd/system/binance-v3-research.service
install -o root -g root -m 0644 "${FILES[4]}" /etc/systemd/system/binance-v3-research-install-worker.service
install -o root -g root -m 0644 "${FILES[5]}" /etc/systemd/system/binance-v3-research-install.path
install -d -o binance-v3-deploy -g binance-v3-deploy -m 0700 /var/lib/binance-v3-deploy/.ssh
{
  printf 'command="/usr/bin/python3 /usr/local/libexec/binance_v3_research_receiver.py",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding '
  cat "$SSH_KEY"
} > /var/lib/binance-v3-deploy/.ssh/authorized_keys
chown binance-v3-deploy:binance-v3-deploy /var/lib/binance-v3-deploy/.ssh/authorized_keys
chmod 0600 /var/lib/binance-v3-deploy/.ssh/authorized_keys

systemctl daemon-reload
# Enable only the isolated request watcher. The collector unit remains disabled and stopped.
systemctl enable --now binance-v3-research-install.path
echo "BINANCE_V3_DEPLOY_CHANNEL_BOOTSTRAP_OK"
echo "Existing research account/data/venv/env preserved; V3 collector remains disabled and stopped."
trap - ERR
