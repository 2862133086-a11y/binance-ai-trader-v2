"""普通模拟账户SQLite备份、校验和安全恢复命令。

示例：
    python -m backend.trading.paper_account_backup backup --database ... --output ...
    python -m backend.trading.paper_account_backup verify --backup ...
    python -m backend.trading.paper_account_backup restore --backup ... --destination ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from backend.trading.paper_order_state import PaperOrderStateStore


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="备份、校验或恢复普通模拟账户SQLite数据库（仅paper trading）"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    backup = commands.add_parser("backup", help="在线创建经过完整性验证的备份")
    backup.add_argument("--database", required=True, help="当前模拟账户SQLite数据库路径")
    backup.add_argument("--output", required=True, help="新备份文件路径，不允许覆盖")

    verify = commands.add_parser("verify", help="只读验证备份完整性")
    verify.add_argument("--backup", required=True, help="备份文件路径")

    restore = commands.add_parser("restore", help="恢复到全新的数据库路径")
    restore.add_argument("--backup", required=True, help="已验证的备份文件路径")
    restore.add_argument("--destination", required=True, help="新数据库路径，不允许覆盖")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "backup":
            database = Path(args.database)
            if not database.is_file():
                raise FileNotFoundError(f"模拟账户数据库不存在：{database}")
            result = PaperOrderStateStore(database).backup_to(args.output)
        elif args.command == "verify":
            result = PaperOrderStateStore.verify_backup(args.backup)
        else:
            restored = PaperOrderStateStore.restore_to_new_path(
                args.backup, args.destination
            )
            result = {
                "restored_path": str(restored.database_path),
                **PaperOrderStateStore.verify_backup(args.destination),
            }
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
        return 0
    except (OSError, RuntimeError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
