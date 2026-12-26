#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "请使用 sudo 运行此脚本。" >&2
  exit 1
fi

ACTIVATE=false
if [[ "${1:-}" == "--activate" && "$#" -eq 1 ]]; then
  ACTIVATE=true
elif [[ "$#" -ne 0 ]]; then
  echo "用法：$0 [--activate]" >&2
  exit 2
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNIT_SOURCE="${SCRIPT_DIR}/systemd/binance-altcoin-research.service"
APP_DIR="/opt/binance-altcoin-research"
PYTHON="/usr/bin/python3"
UNIT_TARGET="/etc/systemd/system/binance-altcoin-research.service"
PUBLIC_DIR="/var/www/paperharbor/research"
CADDYFILE="/etc/caddy/Caddyfile"
BACKUP_ROOT="/var/backups/binance-altcoin-research-unit"

[[ -f "${UNIT_SOURCE}" && ! -L "${UNIT_SOURCE}" ]] || { echo "systemd unit 缺失或不是普通文件。" >&2; exit 1; }
[[ -x "${PYTHON}" && -f "${APP_DIR}/backend/strategy/altcoin_monitor.py" && -f "${APP_DIR}/backend/strategy/altcoin_public_snapshot.py" ]] || { echo "独立研究副本缺少已审核模块或系统Python。" >&2; exit 1; }
getent passwd binance-altcoin-research >/dev/null || { echo "研究服务用户不存在；拒绝自动创建或更改账户。" >&2; exit 1; }
getent group binance-altcoin-research >/dev/null || { echo "研究服务组不存在。" >&2; exit 1; }
[[ -d "${PUBLIC_DIR}" && ! -L "${PUBLIC_DIR}" ]] || { echo "公开快照目录尚未安全创建。" >&2; exit 1; }
runuser -u binance-altcoin-research -- test -w "${PUBLIC_DIR}" || { echo "研究服务用户没有公开目录写权限。" >&2; exit 1; }
runuser -u caddy -- test -r "${PUBLIC_DIR}" && runuser -u caddy -- test -x "${PUBLIC_DIR}" || { echo "Caddy 无权读取公开目录。" >&2; exit 1; }
[[ -f "${CADDYFILE}" && ! -L "${CADDYFILE}" ]] || { echo "Caddyfile 缺失或不是普通文件。" >&2; exit 1; }
grep -Fq "@altcoinResearch path /research/altcoin-research.json" "${CADDYFILE}" || { echo "Caddy 缺少精确公开快照路径匹配器。" >&2; exit 1; }
grep -Fq "handle @altcoinResearch {" "${CADDYFILE}" || { echo "Caddy 缺少公开快照专用 handle。" >&2; exit 1; }
grep -Fq 'header Cache-Control "no-store"' "${CADDYFILE}" || { echo "Caddy 公开快照路由缺少 no-store 缓存策略。" >&2; exit 1; }
caddy validate --config "${CADDYFILE}" >/dev/null || { echo "Caddy 配置验证失败。" >&2; exit 1; }
systemctl is-active --quiet caddy || { echo "Caddy 服务未处于 active 状态。" >&2; exit 1; }

cd -- "${APP_DIR}"
runuser -u binance-altcoin-research -- "${PYTHON}" -m backend.strategy.altcoin_monitor --help >/dev/null
systemd-analyze verify "${UNIT_SOURCE}"
if [[ "${ACTIVATE}" != true ]]; then
  echo "只读预检通过；未修改 unit、未 reload systemd、未重启服务。"
  echo "确认目录ACL、Caddy精确路由和unit内容后，才可追加 --activate。"
  exit 0
fi

if [[ -L "${UNIT_TARGET}" ]]; then
  echo "现有 systemd unit 是符号链接，拒绝覆盖。" >&2
  exit 1
fi
[[ -f "${UNIT_TARGET}" ]] || { echo "现有 systemd unit 不存在；拒绝创建或启用新服务。" >&2; exit 1; }
install -d -o root -g root -m 0700 "${BACKUP_ROOT}"
BACKUP="${BACKUP_ROOT}/binance-altcoin-research.service.$(date -u +%Y%m%dT%H%M%SZ).bak"
cp -a "${UNIT_TARGET}" "${BACKUP}"
chmod 0600 "${BACKUP}"
if ! install -o root -g root -m 0644 "${UNIT_SOURCE}" "${UNIT_TARGET}" || ! systemd-analyze verify "${UNIT_TARGET}"; then
  cp -a "${BACKUP}" "${UNIT_TARGET}"
  exit 1
fi
systemctl daemon-reload
if ! systemctl restart binance-altcoin-research.service; then
  cp -a "${BACKUP}" "${UNIT_TARGET}"
  systemctl daemon-reload
  systemctl restart binance-altcoin-research.service || true
  echo "新unit启动失败，已恢复旧unit；请检查服务日志。" >&2
  exit 1
fi
systemctl --no-pager --full status binance-altcoin-research.service
