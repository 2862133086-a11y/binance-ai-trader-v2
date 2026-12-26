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

BACKUP=""
ACTIVATION_STARTED=false
WAS_ACTIVE=false

rollback_activation() {
  local exit_code=$?
  trap - EXIT
  if [[ "${ACTIVATION_STARTED}" == true && "${exit_code}" -ne 0 && -n "${BACKUP}" && -f "${BACKUP}" ]]; then
    echo "部署步骤失败，正在恢复原 systemd unit..." >&2
    local restore_tmp=""
    if ! restore_tmp="$(mktemp "${UNIT_TARGET}.rollback.XXXXXX")"; then
      echo "严重警告：无法创建唯一的回滚临时文件；原备份保留在：${BACKUP}" >&2
      exit "${exit_code}"
    fi
    if install -o root -g root -m 0644 "${BACKUP}" "${restore_tmp}" && mv -f -- "${restore_tmp}" "${UNIT_TARGET}"; then
      if systemctl daemon-reload; then
        if [[ "${WAS_ACTIVE}" == true ]]; then
          systemctl restart binance-altcoin-research.service || echo "警告：旧 unit 已恢复，但旧服务未能重新启动。" >&2
        else
          systemctl stop binance-altcoin-research.service || true
        fi
      else
        echo "严重警告：旧 unit 文件已恢复，但 systemd daemon-reload 失败。" >&2
      fi
    else
      rm -f -- "${restore_tmp}"
      echo "严重警告：无法恢复旧 unit 文件，请使用备份手动恢复：${BACKUP}" >&2
    fi
  fi
  exit "${exit_code}"
}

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
[[ ! -L "${BACKUP_ROOT}" ]] || { echo "备份目录是符号链接，拒绝继续。" >&2; exit 1; }
install -d -o root -g root -m 0700 "${BACKUP_ROOT}"
[[ -d "${BACKUP_ROOT}" && ! -L "${BACKUP_ROOT}" ]] || { echo "备份目录不安全。" >&2; exit 1; }
[[ "$(stat -c '%U:%G:%a' "${BACKUP_ROOT}")" == "root:root:700" ]] || { echo "备份目录必须为 root:root 0700。" >&2; exit 1; }
BACKUP="${BACKUP_ROOT}/binance-altcoin-research.service.$(date -u +%Y%m%dT%H%M%SZ).bak"
cp -a "${UNIT_TARGET}" "${BACKUP}"
chmod 0600 "${BACKUP}"
if systemctl is-active --quiet binance-altcoin-research.service; then
  WAS_ACTIVE=true
fi
trap rollback_activation EXIT
ACTIVATION_STARTED=true
install -o root -g root -m 0644 "${UNIT_SOURCE}" "${UNIT_TARGET}"
systemd-analyze verify "${UNIT_TARGET}"
systemctl daemon-reload
systemctl restart binance-altcoin-research.service
ACTIVATION_STARTED=false
trap - EXIT
systemctl --no-pager --full status binance-altcoin-research.service
