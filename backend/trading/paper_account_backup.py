"""普通模拟账户SQLite备份、校验和安全恢复命令。

示例：
    python -m backend.trading.paper_account_backup backup --database ... --output ...
    python -m backend.trading.paper_account_backup verify --backup ...
    python -m backend.trading.paper_account_backup restore --backup ... --destination ...
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Sequence

from backend.market_data.binance_futures import get_futures_price
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader
from backend.trading.paper_trading_service import PaperTradingService
from backend.trading.trading_engine import TradingEngine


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

    pause = commands.add_parser("pause", help="紧急暂停账户新开仓，不影响平仓")
    pause.add_argument("--database", required=True, help="模拟账户SQLite数据库路径")
    pause.add_argument("--account-key", required=True, help="模拟账户标识")
    pause.add_argument("--reason", default="operator emergency pause", help="暂停原因")

    resume = commands.add_parser("resume", help="恢复账户新开仓；有效租约存在时会拒绝")
    resume.add_argument("--database", required=True, help="模拟账户SQLite数据库路径")
    resume.add_argument("--account-key", required=True, help="模拟账户标识")

    status = commands.add_parser("status", help="只读查看模拟账户、活动订单和暂停审计")
    status.add_argument("--database", required=True, help="模拟账户SQLite数据库路径")
    status.add_argument("--account-key", required=True, help="模拟账户标识")

    emergency_close = commands.add_parser(
        "emergency-close", help="使用最新公开价格紧急平掉普通模拟账户当前持仓"
    )
    emergency_close.add_argument("--database", required=True, help="模拟账户SQLite数据库路径")
    emergency_close.add_argument("--account-key", required=True, help="模拟账户标识")
    emergency_close.add_argument(
        "--confirm", required=True, help="必须精确输入 PAPER-EMERGENCY-CLOSE"
    )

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
        elif args.command == "pause":
            if not Path(args.database).is_file():
                raise FileNotFoundError(f"模拟账户数据库不存在：{args.database}")
            store = PaperOrderStateStore(args.database)
            control = store.get_account_control(args.account_key)
            control = store.set_account_trading_paused(
                args.account_key, True, reason=args.reason,
                expected_version=control["version"], actor="cli",
            )
            active_open_order_ids = []
            for order in store.list_orders(active_only=True, account_key=args.account_key):
                intent = store.get_order_intent(args.account_key, order.order_id)
                if intent is not None and intent.get("intent_type") == "OPEN":
                    active_open_order_ids.append(order.order_id)
            result = {
                "status": "paused", "control": control,
                "active_open_order_ids": active_open_order_ids,
                "note": "已有开仓订单不会自动撤销；平仓仍可执行。",
            }
        elif args.command == "resume":
            if not Path(args.database).is_file():
                raise FileNotFoundError(f"模拟账户数据库不存在：{args.database}")
            store = PaperOrderStateStore(args.database)
            control = store.get_account_control(args.account_key)
            control = store.set_account_trading_paused(
                args.account_key, False, expected_version=control["version"],
                actor="cli",
            )
            result = {"status": "active", "control": control}
        elif args.command == "status":
            if not Path(args.database).is_file():
                raise FileNotFoundError(f"模拟账户数据库不存在：{args.database}")
            store = PaperOrderStateStore(args.database)
            snapshot = store.load_account_snapshot(args.account_key)
            active_orders = []
            for order in store.list_orders(active_only=True, account_key=args.account_key):
                intent = store.get_order_intent(args.account_key, order.order_id)
                active_orders.append({
                    "order_id": order.order_id, "symbol": order.symbol,
                    "side": order.side, "quantity": order.quantity,
                    "status": order.status, "filled_quantity": order.filled_quantity,
                    "remaining_quantity": max(0.0, order.quantity - order.filled_quantity),
                    "version": order.version, "intent_type": intent.get("intent_type") if intent else None,
                    "updated_at": order.updated_at,
                })
            result = {
                "account_key": args.account_key,
                "account_snapshot": snapshot,
                "control": store.get_account_control(args.account_key),
                "active_orders": active_orders,
                "control_audit": store.list_account_control_events(args.account_key, limit=50),
            }
        elif args.command == "emergency-close":
            if args.confirm != "PAPER-EMERGENCY-CLOSE":
                raise ValueError("紧急平仓确认口令不正确；未执行任何操作")
            if not Path(args.database).is_file():
                raise FileNotFoundError(f"模拟账户数据库不存在：{args.database}")
            store = PaperOrderStateStore(args.database)
            persisted_snapshot = store.load_account_snapshot(args.account_key)
            if persisted_snapshot is None or not isinstance(persisted_snapshot.get("state"), dict):
                raise ValueError("模拟账户快照不存在或格式无效")
            persisted_config = persisted_snapshot["state"]
            trader = PaperTrader(
                initial_balance=persisted_config.get("initial_balance", 200.0),
                fee_rate=persisted_config.get("fee_rate", 0.001),
                slippage_rate=persisted_config.get("slippage_rate", 0.0005),
                max_daily_loss_percent=persisted_config.get("max_daily_loss_percent", 0.02),
                max_consecutive_losses=persisted_config.get("max_consecutive_losses", 3),
                cooldown_seconds=persisted_config.get("cooldown_seconds", 300.0),
                allow_short=persisted_config.get("allow_short", False),
                state_store=store, account_key=args.account_key,
            )
            if trader.position is None:
                raise ValueError("模拟账户当前没有持仓")
            quote = get_futures_price(trader.position.symbol)
            if not isinstance(quote, dict) or quote.get("status") != "success":
                raise RuntimeError("无法获取最新公开永续价格，紧急平仓未执行")
            try:
                exit_price = float(quote.get("price"))
            except (TypeError, ValueError, OverflowError) as error:
                raise RuntimeError("公开价格格式无效，紧急平仓未执行") from error
            if not math.isfinite(exit_price) or exit_price <= 0:
                raise RuntimeError("公开价格无效，紧急平仓未执行")
            engine = TradingEngine(paper_trader=trader)
            service = PaperTradingService(
                trading_engine=engine, order_state_store=store,
                account_key=args.account_key, require_account_lease=True,
            )
            try:
                result = service.close_position(exit_price, reason="emergency")
            finally:
                service.close()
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
