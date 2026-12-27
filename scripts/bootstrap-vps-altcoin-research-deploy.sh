#!/usr/bin/env bash
set -Eeuo pipefail
umask 077
if [[ "$#" -ne 2 || "$EUID" -ne 0 ]]; then echo "用法：sudo $0 /path/to/release-ed25519.pub /path/to/altcoin-deploy-ssh.pub" >&2; exit 2; fi
ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
SIGNING_KEY="$1"; SSH_KEY="$2"
RECEIVER_SOURCE="$ROOT/scripts/binance_altcoin_research_receiver.py"
INSTALLER_SOURCE="$ROOT/deploy/binance_altcoin_research_installer.py"
EXPECTED_RECEIVER_GIT_BLOB="0ff8e0a81b0291945497af4a7fcefae6a795e2f0"
EXPECTED_INSTALLER_GIT_BLOB="14d1eff29cc72af97e7b3f93cacdabb36986889b"
[[ -f "$SIGNING_KEY" && ! -L "$SIGNING_KEY" && -f "$SSH_KEY" && ! -L "$SSH_KEY" ]] || { echo "公钥文件无效。" >&2; exit 1; }
[[ -f "$RECEIVER_SOURCE" && ! -L "$RECEIVER_SOURCE" && -f "$INSTALLER_SOURCE" && ! -L "$INSTALLER_SOURCE" ]] || { echo "部署源码缺失。" >&2; exit 1; }
[[ "$(python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())' < "$RECEIVER_SOURCE")" == "$EXPECTED_RECEIVER_GIT_BLOB" ]] || { echo "receiver Git blob SHA-1校验失败。" >&2; exit 1; }
[[ "$(python3 -c 'import hashlib,sys;d=sys.stdin.buffer.read();print(hashlib.sha1(b"blob "+str(len(d)).encode()+b"\0"+d).hexdigest())' < "$INSTALLER_SOURCE")" == "$EXPECTED_INSTALLER_GIT_BLOB" ]] || { echo "installer Git blob SHA-1校验失败。" >&2; exit 1; }
openssl pkey -pubin -in "$SIGNING_KEY" -noout >/dev/null
openssl pkey -pubin -in "$SIGNING_KEY" -text -noout | grep -q ED25519 || { echo "签名公钥必须是Ed25519。" >&2; exit 1; }
grep -Eq '^ssh-ed25519[[:space:]]+[A-Za-z0-9+/=]+' "$SSH_KEY"; ssh-keygen -lf "$SSH_KEY" >/dev/null
TARGET="/opt/binance-altcoin-research"
[[ -d "$TARGET" && ! -L "$TARGET" ]] || { echo "研究应用目录不存在或是符号链接；拒绝创建/替换。" >&2; exit 1; }
[[ "$(stat -c '%u' "$TARGET")" == "0" ]] || { echo "研究应用目录必须由root拥有。" >&2; exit 1; }
(( ( 8#$(stat -c '%a' "$TARGET") & 0022 ) == 0 )) || { echo "研究应用目录可被组或其他用户写入。" >&2; exit 1; }
id binance-altcoin-research >/dev/null 2>&1 || { echo "现有研究服务账户不存在。" >&2; exit 1; }
runuser -u binance-altcoin-research -- test -x "$TARGET" || { echo "研究服务账户无法进入应用目录；拒绝修改现有权限。" >&2; exit 1; }
[[ -d "$TARGET/backend" && ! -L "$TARGET/backend" ]] || { echo "backend目录不存在或是符号链接。" >&2; exit 1; }
[[ "$(stat -c %u "$TARGET/backend")" == "0" ]] || { echo "backend目录必须由root拥有。" >&2; exit 1; }
(( ( 8#$(stat -c %a "$TARGET/backend") & 0022 ) == 0 )) || { echo "backend目录权限不安全。" >&2; exit 1; }
runuser -u binance-altcoin-research -- test -x "$TARGET/backend" && runuser -u binance-altcoin-research -- test -r "$TARGET/backend/strategy/altcoin_monitor.py" || { echo "研究服务账户无法读取当前入口文件。" >&2; exit 1; }
getent group binance-altcoin-research >/dev/null || { echo "现有研究服务组不存在。" >&2; exit 1; }
SERVICE="binance-altcoin-research.service"
systemctl is-active --quiet "$SERVICE" || { echo "现有研究服务必须处于active状态；拒绝初始化。" >&2; exit 1; }
[[ "$(systemctl show -p User --value "$SERVICE")" == "binance-altcoin-research" ]] || { echo "研究服务User不匹配。" >&2; exit 1; }
[[ "$(systemctl show -p Group --value "$SERVICE")" == "binance-altcoin-research" ]] || { echo "研究服务Group不匹配。" >&2; exit 1; }
[[ "$(systemctl show -p WorkingDirectory --value "$SERVICE")" == "/opt/binance-altcoin-research" ]] || { echo "研究服务WorkingDirectory不匹配。" >&2; exit 1; }
[[ -z "$(systemctl show -p DropInPaths --value "$SERVICE")" ]] || { echo "研究服务存在未审查的systemd drop-in；拒绝初始化。" >&2; exit 1; }
EXEC_START="$(systemctl show -p ExecStart --value "$SERVICE")"
[[ "$EXEC_START" == *"argv[]=/usr/bin/python3 -m backend.strategy.altcoin_monitor --interval 5m --limit 100 --max-symbols 20 --min-quote-volume 5000000 --interval-seconds 300 --output /var/lib/binance-altcoin-research/altcoin_scan_history.jsonl --public-output /var/www/paperharbor/research/altcoin-research.json"* ]] || { echo "研究服务ExecStart不匹配；拒绝初始化。" >&2; exit 1; }
[[ "$(systemctl show -p ProtectSystem --value "$SERVICE")" == "strict" && "$(systemctl show -p NoNewPrivileges --value "$SERVICE")" == "yes" && "$(systemctl show -p PrivateTmp --value "$SERVICE")" == "yes" ]] || { echo "研究服务安全加固属性不匹配。" >&2; exit 1; }
[[ -d /var/www/paperharbor/research && ! -L /var/www/paperharbor/research ]] || { echo "公开快照目录不存在。" >&2; exit 1; }
runuser -u binance-altcoin-research -- test -w /var/www/paperharbor/research || { echo "研究服务账户无法写入公开快照目录。" >&2; exit 1; }
runuser -u caddy -- test -r /var/www/paperharbor/research || { echo "Caddy账户无法读取公开快照目录。" >&2; exit 1; }
[[ -x /usr/bin/openssl && -x /usr/bin/systemctl ]] || { echo "缺少系统工具。" >&2; exit 1; }
if id altcoin-deploy >/dev/null 2>&1 || getent group altcoin-deploy >/dev/null || [[ -e /var/lib/altcoin-deploy || -e /var/lib/binance-altcoin-deploy || -e /etc/sudoers.d/altcoin-research-deploy || -e /etc/binance-altcoin-deploy || -e /usr/local/libexec/binance_altcoin_research_receiver.py || -e /usr/local/sbin/binance-altcoin-research-install ]]; then
  echo "发现同名预存组件；拒绝覆盖。" >&2; exit 1
fi
[[ -d /usr/local/libexec && ! -L /usr/local/libexec ]] || { echo "/usr/local/libexec目录不存在或不安全。" >&2; exit 1; }
SUDOERS_TMP="$(mktemp /run/altcoin-research-sudoers.XXXXXX)"
printf '%s\\n' 'altcoin-deploy ALL=(root) NOPASSWD: /usr/local/sbin/binance-altcoin-research-install ""' > "$SUDOERS_TMP"
chown root:root "$SUDOERS_TMP"; chmod 0440 "$SUDOERS_TMP"
visudo -cf "$SUDOERS_TMP" >/dev/null
GROUP_CREATED=0
USER_CREATED=0
BOOTSTRAP_COMPLETE=0
cleanup_bootstrap() {
  local result=$?
  if [[ "$BOOTSTRAP_COMPLETE" != "1" ]]; then
    rm -f /etc/sudoers.d/altcoin-research-deploy /usr/local/libexec/binance_altcoin_research_receiver.py /usr/local/sbin/binance-altcoin-research-install /etc/binance-altcoin-deploy/release-ed25519.pub /var/lib/binance-altcoin-deploy/state/last-run-id
    rmdir /var/lib/binance-altcoin-deploy/state /var/lib/binance-altcoin-deploy/incoming /var/lib/binance-altcoin-deploy /etc/binance-altcoin-deploy 2>/dev/null || true
    if [[ "$USER_CREATED" == "1" ]]; then userdel --remove altcoin-deploy >/dev/null 2>&1 || true; fi
    if [[ "$GROUP_CREATED" == "1" ]]; then groupdel altcoin-deploy >/dev/null 2>&1 || true; fi
  fi
  rm -f "$SUDOERS_TMP"
  return "$result"
}
trap cleanup_bootstrap EXIT
groupadd --system altcoin-deploy
GROUP_CREATED=1
useradd --system --gid altcoin-deploy --home-dir /var/lib/altcoin-deploy --create-home --shell /bin/bash altcoin-deploy
USER_CREATED=1
passwd -l altcoin-deploy >/dev/null
install -d -o root -g root -m 0755 /var/lib/binance-altcoin-deploy
install -d -o altcoin-deploy -g altcoin-deploy -m 0700 /var/lib/binance-altcoin-deploy/incoming
install -d -o root -g root -m 0700 /var/lib/binance-altcoin-deploy/state
printf '0\n' > /var/lib/binance-altcoin-deploy/state/last-run-id
chown root:root /var/lib/binance-altcoin-deploy/state/last-run-id; chmod 0600 /var/lib/binance-altcoin-deploy/state/last-run-id
install -d -o root -g root -m 0755 /etc/binance-altcoin-deploy
install -o root -g root -m 0644 "$SIGNING_KEY" /etc/binance-altcoin-deploy/release-ed25519.pub
install -o root -g root -m 0755 "$RECEIVER_SOURCE" /usr/local/libexec/binance_altcoin_research_receiver.py
install -o root -g root -m 0755 "$INSTALLER_SOURCE" /usr/local/sbin/binance-altcoin-research-install
install -d -o altcoin-deploy -g altcoin-deploy -m 0700 /var/lib/altcoin-deploy/.ssh
{
  printf 'command="/usr/bin/python3 /usr/local/libexec/binance_altcoin_research_receiver.py",no-agent-forwarding,no-port-forwarding,no-pty,no-user-rc,no-X11-forwarding '
  cat "$SSH_KEY"
} > /var/lib/altcoin-deploy/.ssh/authorized_keys
chown altcoin-deploy:altcoin-deploy /var/lib/altcoin-deploy/.ssh/authorized_keys; chmod 0600 /var/lib/altcoin-deploy/.ssh/authorized_keys
printf '%s\n' 'altcoin-deploy ALL=(root) NOPASSWD: /usr/local/sbin/binance-altcoin-research-install ""' > /etc/sudoers.d/altcoin-research-deploy
chown root:root /etc/sudoers.d/altcoin-research-deploy; chmod 0440 /etc/sudoers.d/altcoin-research-deploy
visudo -cf /etc/sudoers.d/altcoin-research-deploy >/dev/null
echo "ALTCOIN_RESEARCH_BOOTSTRAP_OK"
echo "未修改sshd_config、全局sudoers、Caddy、systemd、应用数据或交易配置。"
