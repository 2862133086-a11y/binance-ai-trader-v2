#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "请使用 sudo 运行此脚本。" >&2
  exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
UNIT_SOURCE="${SCRIPT_DIR}/systemd/binance-altcoin-research.service"
APP_DIR="/opt/binance-ai-trader-v2"
PYTHON="${APP_DIR}/.venv/bin/python"
UNIT_TARGET="/etc/systemd/system/binance-altcoin-research.service"

if [[ ! -f "${UNIT_SOURCE}" ]]; then
  echo "缺少systemd unit文件：${UNIT_SOURCE}" >&2
  exit 1
fi
if [[ ! -x "${PYTHON}" || ! -f "${APP_DIR}/backend/strategy/altcoin_monitor.py" ]]; then
  echo "正式部署目录缺少监控模块或Python虚拟环境；请先安全更新 /opt/binance-ai-trader-v2。" >&2
  exit 1
fi

if ! getent passwd binance-altcoin-research >/dev/null; then
  useradd --system --user-group --home-dir /var/lib/binance-altcoin-research --shell /usr/sbin/nologin binance-altcoin-research
fi

install -o root -g root -m 0644 "${UNIT_SOURCE}" "${UNIT_TARGET}"
systemd-analyze verify "${UNIT_TARGET}"
cd -- "${APP_DIR}"
runuser -u binance-altcoin-research -- "${PYTHON}" -m backend.strategy.altcoin_monitor --help >/dev/null
systemctl daemon-reload
systemctl enable --now binance-altcoin-research.service
systemctl --no-pager --full status binance-altcoin-research.service
