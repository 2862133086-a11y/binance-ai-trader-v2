#!/usr/bin/env bash
set -euo pipefail

GROUP="binance-archive-coordination"
DIRECTORY="/var/lib/binance-archive-coordination"
DATABASE="${DIRECTORY}/archive_activity.sqlite3"
USERS=(
  binance-market-archive
  binance-funding-archive
  binance-trader
  binance-funding-research
)

if [[ "$(id -u)" -ne 0 ]]; then
  echo "请使用root权限运行此脚本" >&2
  exit 1
fi

if ! getent group "$GROUP" >/dev/null; then
  groupadd --system "$GROUP"
fi

for user in "${USERS[@]}"; do
  if ! getent passwd "$user" >/dev/null; then
    echo "缺少服务账户：$user；请先按deploy/README.md创建全部服务账户" >&2
    exit 1
  fi
  usermod --append --groups "$GROUP" "$user"
done

if [[ -L "$DIRECTORY" || -L "$DATABASE" ]]; then
  echo "拒绝使用符号链接协调目录或数据库" >&2
  exit 1
fi
install -d -o root -g "$GROUP" -m 2770 "$DIRECTORY"
if [[ -d "$DATABASE" ]]; then
  echo "协调数据库路径不能是目录" >&2
  exit 1
fi
if [[ ! -e "$DATABASE" ]]; then
  install -o root -g "$GROUP" -m 0660 /dev/null "$DATABASE"
else
  chown root:"$GROUP" "$DATABASE"
  chmod 0660 "$DATABASE"
fi

echo "共享归档活动协调库已准备：$DATABASE"
echo "请重启相关systemd服务，使SupplementaryGroups生效。"
