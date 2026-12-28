"""AI 模拟交易核心模块。

支持：
1. 单仓位管理
2. 开仓和平仓手续费
3. 开仓和平仓滑点
4. 自动止损监控
5. 普通币种和山寨币仓位限制
6. 单笔风险审核
7. 交易历史记录
8. 交易安全审核
9. 普通账户默认关闭做空；只有显式 allow_short=True 才允许研究/测试开仓

注意：当前版本不模拟杠杆、保证金和强平；显式开启做空不代表已覆盖跳空、保证金不足或强平风险。
"""

import json
import math
import os
import tempfile
import threading
import time
import uuid
 
from backend.security.runtime_mode import enforce_paper_only_mode
from functools import wraps
from dataclasses import asdict, dataclass, field
from backend.risk.position_change_guard import evaluate_risk_increase
from pathlib import Path

from backend.risk.position_sizer import (
    MAX_ALTCOIN_POSITION_PERCENT,
    MAX_ALTCOIN_RISK_PERCENT,
    MAX_POSITION_PERCENT,
    MAX_RISK_PERCENT,
)
from backend.risk.trade_guard import check_trade_permission
from backend.risk.account_risk import AccountRiskManager


MAX_POSITION_RATIO = MAX_POSITION_PERCENT
MAX_ALTCOIN_POSITION_RATIO = MAX_ALTCOIN_POSITION_PERCENT
_UNSET = object()


def _synchronized(method):
    """串行化模拟账户的状态变更，允许同线程嵌套调用。"""

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


def _reject_json_constant(value):
    raise ValueError(f"账户状态文件包含非法数值：{value}")


def _validate_json_values(value):
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return

    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("账户状态包含非有限数字")
        return

    if isinstance(value, list):
        for item in value:
            _validate_json_values(item)
        return

    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("账户状态字典键必须是字符串")
            _validate_json_values(item)
        return

    raise ValueError("账户状态包含不支持的数据类型")


def _valid_number(value):
    """检查有限数字，拒绝 bool 和无法转换的极大整数。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False

    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


@dataclass
class Position:
    symbol: str
    side: str
    quantity: float
    entry_price: float
    stop_loss: float
    entry_fee: float
    entry_reference_price: float
    entry_slippage: float
    is_altcoin: bool = False
    take_profit: float | None = None
    entry_order_id: str | None = None
    realized_gross_pnl: float = 0.0
    realized_quantity: float = 0.0
    realized_entry_fee: float = 0.0
    realized_exit_fee: float = 0.0
    realized_entry_slippage: float = 0.0
    realized_exit_slippage: float = 0.0
    close_order_id: str | None = None
    close_order_filled_quantity: float = 0.0
    position_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    funding_ledger_version_at_open: int | None = None
    cumulative_funding_cashflow_at_open: str | None = None


@dataclass
class PaperTrader:
    initial_balance: float = 200.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.0005
    max_daily_loss_percent: float = 0.02
    max_consecutive_losses: int = 3
    state_file: str | None = None
    state_store: object | None = None
    account_key: str = "paper-main"
    cooldown_seconds: float = 300.0
    # 完整保证金/强平模型完成前，普通模拟账户默认禁止做空。
    allow_short: bool = False
    # 保持在新增字段末尾，避免改变既有位置参数顺序。
    account_lease_owner_id: str | None = None

    balance: float = field(init=False)
    bankrupt: bool = field(default=False, init=False)
    last_stop_loss_timestamp: float | None = field(default=None, init=False)
    account_risk_manager: AccountRiskManager = field(init=False)
    position: Position | None = field(default=None, init=False)
    history: list = field(default_factory=list, init=False)
    funding_reconciliation_required: bool = field(default=False, init=False)

    def __post_init__(self):
        enforce_paper_only_mode()
        self._lock = threading.RLock()

        if not _valid_number(self.initial_balance):
            raise ValueError("初始资金必须是有效数字")

        if not _valid_number(self.fee_rate):
            raise ValueError("手续费比例无效")

        if not _valid_number(self.slippage_rate):
            raise ValueError("滑点比例无效")

        if not isinstance(self.allow_short, bool):
            raise ValueError("allow_short 必须是布尔值")
        if self.account_lease_owner_id is not None and (
            not isinstance(self.account_lease_owner_id, str)
            or not self.account_lease_owner_id.strip()
        ):
            raise ValueError("account_lease_owner_id无效")

        if (
            not _valid_number(self.cooldown_seconds)
            or self.cooldown_seconds < 0
            or self.cooldown_seconds > 86400
        ):
            raise ValueError("止损后冷却时间必须在0到86400秒之间")

        self.initial_balance = float(self.initial_balance)
        self.fee_rate = float(self.fee_rate)
        self.slippage_rate = float(self.slippage_rate)
        self.cooldown_seconds = float(self.cooldown_seconds)

        if self.initial_balance <= 0:
            raise ValueError("初始资金必须大于零")

        if not 0 <= self.fee_rate <= 0.01:
            raise ValueError("手续费比例必须在0到1%之间")

        if not 0 <= self.slippage_rate <= 0.02:
            raise ValueError("滑点比例必须在0到2%之间")

        self.balance = self.initial_balance
        self.account_risk_manager = AccountRiskManager(
            max_daily_loss_percent=self.max_daily_loss_percent,
            max_consecutive_losses=self.max_consecutive_losses,
        )

        self._state_version = 0
        if self.state_store is not None:
            if self.state_file is not None:
                raise ValueError("state_store 与 state_file 不能同时配置")
            if (
                not callable(getattr(self.state_store, "load_account_snapshot", None))
                or not callable(getattr(self.state_store, "save_account_snapshot", None))
                or not callable(getattr(self.state_store, "commit_account_fill", None))
            ):
                raise ValueError("state_store 不支持普通模拟账户持久化接口")
            if (
                not isinstance(self.account_key, str)
                or not self.account_key.strip()
                or len(self.account_key.strip()) > 128
            ):
                raise ValueError("account_key 无效")
            self.account_key = self.account_key.strip()
            snapshot = self.state_store.load_account_snapshot(self.account_key)
            if snapshot is None:
                self._persist_state()
            else:
                self._load_state(payload=snapshot["state"])
                self._state_version = snapshot["version"]

        if self.state_file is not None:
            if (
                not isinstance(self.state_file, (str, os.PathLike))
                or not str(self.state_file).strip()
            ):
                raise ValueError("state_file 必须是有效文件路径")

            candidate = Path(self.state_file).expanduser()
            self.state_file = Path(os.path.abspath(candidate))
            if self.state_file.is_symlink():
                raise ValueError("模拟账户状态文件不能是符号链接")
            for parent in self.state_file.parents:
                if parent.is_symlink():
                    raise ValueError("模拟账户状态文件路径不能经过符号链接目录")
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            # Re-check after creating missing directories.
            if self.state_file.is_symlink() or any(
                parent.is_symlink() for parent in self.state_file.parents
            ):
                raise ValueError("模拟账户状态文件路径不能经过符号链接")

            if self.state_file.exists():
                self._load_state()
            else:
                self._persist_state()

    def _validate_state_file_path(self):
        """每次读取/写入前重新拒绝状态文件和父目录符号链接。"""
        if self.state_file is None:
            return
        if self.state_file.is_symlink():
            raise ValueError("模拟账户状态文件不能是符号链接")
        for parent in self.state_file.parents:
            if parent.is_symlink():
                raise ValueError("模拟账户状态文件路径不能经过符号链接目录")

    def _persist_state(
        self,
        balance=None,
        position=_UNSET,
        history=None,
        risk_state=None,
        bankrupt=None,
        paper_order_id=None,
        paper_order_version=None,
        paper_order_event_id=None,
        paper_order_fill_quantity=None,
        paper_order_fill_price=None,
        paper_order_fill_fee=None,
        paper_order_partial_fill_quantity=None,
        paper_order_partial_fill_price=None,
        paper_order_partial_fill_fee=None,
        paper_order_event_time=None,
        paper_order_cancel=False,
        paper_order_registration=None,
        unified_pyramid_ledger=None,
        unified_pyramid_fill=None,
    ):
        """原子保存余额、持仓、历史和账户风险状态。"""
        if self.state_file is None and self.state_store is None:
            return
        self._validate_state_file_path()

        selected_position = (
            self.position
            if position is _UNSET
            else position
        )
        selected_history = (
            self.history
            if history is None
            else history
        )
        selected_balance = (
            self.balance
            if balance is None
            else balance
        )
        selected_risk_state = (
            self.account_risk_manager.snapshot()
            if risk_state is None
            else risk_state
        )
        selected_bankrupt = (
            self.bankrupt if bankrupt is None else bankrupt
        )
        if not isinstance(selected_bankrupt, bool):
            raise ValueError("破产标记必须是布尔值")

        payload = {
            "version": 1,
            "initial_balance": self.initial_balance,
            "fee_rate": self.fee_rate,
            "slippage_rate": self.slippage_rate,
            "max_daily_loss_percent": self.max_daily_loss_percent,
            "max_consecutive_losses": self.max_consecutive_losses,
            "cooldown_seconds": self.cooldown_seconds,
            "allow_short": self.allow_short,
            "last_stop_loss_timestamp": self.last_stop_loss_timestamp,
            "balance": selected_balance,
            "bankrupt": selected_bankrupt,
            "position": (
                asdict(selected_position)
                if selected_position is not None
                else None
            ),
            "history": selected_history,
            "account_risk": selected_risk_state,
        }

        if (
            self.state_store is not None
            and paper_order_id is None
            and paper_order_registration is None
        ):
            snapshot_loader = getattr(self.state_store, "load_account_snapshot", None)
            reconciliation_marker = getattr(
                self.state_store, "mark_funding_ledger_reconciliation_required", None
            )
            if not callable(snapshot_loader) or not callable(reconciliation_marker):
                raise RuntimeError(
                    "无订单成交证据的Paper持仓变更要求支持资金费账本对账标记"
                )
            previous_snapshot = snapshot_loader(self.account_key)
            previous_state = (
                previous_snapshot.get("state")
                if isinstance(previous_snapshot, dict) else None
            )
            previous_position = (
                previous_state.get("position")
                if isinstance(previous_state, dict) else None
            )
            next_position = payload["position"]
            lifecycle_fields = (
                "position_id", "symbol", "side", "quantity", "entry_price",
                "entry_fee", "entry_reference_price", "entry_slippage",
                "realized_gross_pnl", "realized_quantity", "realized_entry_fee",
                "realized_exit_fee", "realized_entry_slippage",
                "realized_exit_slippage", "entry_order_id",
                "close_order_filled_quantity", "funding_ledger_version_at_open",
                "cumulative_funding_cashflow_at_open",
            )
            position_changed = (previous_position is None) != (next_position is None)
            if previous_position is not None and next_position is not None:
                position_changed = any(
                    previous_position.get(field) != next_position.get(field)
                    for field in lifecycle_fields
                )
            if position_changed:
                reconciliation_marker(self.account_key)
                payload["funding_reconciliation_required"] = True
                self.funding_reconciliation_required = True

        _validate_json_values(payload)

        def sync_committed_fill_state(result, label):
            persisted_state = result.get("account_state")
            if not isinstance(persisted_state, dict):
                raise RuntimeError(f"{label}缺少持久化账户快照")
            version = result.get("account_version")
            if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                raise RuntimeError(f"{label}返回无效账户版本")
            # The SQLite transaction is authoritative. Reload its canonical
            # snapshot after both fresh commits and idempotent replays so any
            # transaction-local ledger/history updates reach in-memory state.
            self._load_state(payload=persisted_state)
            self._state_version = version

        if self.state_store is not None:
            if paper_order_registration is not None:
                if paper_order_id is not None or paper_order_cancel:
                    raise ValueError("平仓订单注册不能与其他订单结算参数混用")
                if not isinstance(paper_order_registration, dict):
                    raise ValueError("平仓订单注册参数无效")
                try:
                    result = self.state_store.register_close_order_with_snapshot(
                        **paper_order_registration,
                        account_key=self.account_key,
                        account_state=payload,
                        expected_account_version=self._state_version,
                        lease_owner_id=self.account_lease_owner_id,
                    )
                    self._state_version = result["account_version"]
                    return result
                except Exception as error:
                    raise RuntimeError(f"平仓订单与账户持仓原子注册失败：{error}") from error
            if paper_order_id is not None:
                scoped_lookup = getattr(self.state_store, "get_order_for_account", None)
                if not callable(scoped_lookup):
                    raise RuntimeError("账户订单提交要求支持账户归属核验的state_store")
                try:
                    scoped_order = scoped_lookup(self.account_key, paper_order_id)
                except Exception as error:
                    raise RuntimeError(f"账户订单归属核验失败：{error}") from error
                if scoped_order is None:
                    raise RuntimeError("订单不存在或不属于当前模拟账户，拒绝提交账户成交")
            try:
                if paper_order_id is not None and paper_order_cancel:
                    result = self.state_store.commit_account_cancel(
                        self.account_key,
                        payload,
                        expected_account_version=self._state_version,
                        order_id=paper_order_id,
                        expected_order_version=paper_order_version,
                        event_id=paper_order_event_id,
                        event_time=paper_order_event_time,
                        lease_owner_id=self.account_lease_owner_id,
                    )
                    if result.get("idempotent_replay", False):
                        replay_state = result.get("account_state")
                        if not isinstance(replay_state, dict):
                            raise RuntimeError("撤单幂等回放缺少账户快照")
                        self._load_state(payload=replay_state)
                        self._state_version = result["account_version"]
                    else:
                        self._state_version = result["account_version"]
                    return result
                if paper_order_id is not None and paper_order_partial_fill_quantity is not None:
                    result = self.state_store.commit_account_partial_fill(
                        self.account_key,
                        payload,
                        expected_account_version=self._state_version,
                        order_id=paper_order_id,
                        expected_order_version=paper_order_version,
                        fill_quantity=paper_order_partial_fill_quantity,
                        fill_price=paper_order_partial_fill_price,
                        fill_fee=paper_order_partial_fill_fee,
                        event_id=paper_order_event_id,
                        event_time=paper_order_event_time,
                        lease_owner_id=self.account_lease_owner_id,
                        unified_pyramid_ledger=unified_pyramid_ledger,
                        unified_pyramid_fill=unified_pyramid_fill,
                    )
                    sync_committed_fill_state(result, "增量成交")
                    return result
                if paper_order_id is not None:
                    result = self.state_store.commit_account_fill(
                        self.account_key,
                        payload,
                        expected_account_version=self._state_version,
                        order_id=paper_order_id,
                        expected_order_version=paper_order_version,
                        filled_quantity=paper_order_fill_quantity,
                        average_fill_price=paper_order_fill_price,
                        fill_fee=paper_order_fill_fee,
                        event_id=paper_order_event_id,
                        event_time=time.time(),
                        lease_owner_id=self.account_lease_owner_id,
                    )
                    sync_committed_fill_state(result, "原子成交")
                    return result
                else:
                    self._state_version = self.state_store.save_account_snapshot(
                        self.account_key,
                        payload,
                        expected_version=self._state_version,
                        lease_owner_id=self.account_lease_owner_id,
                    )
            except Exception as error:
                raise RuntimeError(f"模拟账户SQLite事务提交失败：{error}") from error
            return

        temp_path = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.state_file.parent,
                prefix=self.state_file.name + ".",
                suffix=".tmp",
                delete=False,
            ) as file:
                temp_path = Path(file.name)
                json.dump(
                    payload,
                    file,
                    ensure_ascii=False,
                    indent=2,
                    allow_nan=False,
                )
                file.flush()
                os.fsync(file.fileno())

            os.replace(temp_path, self.state_file)

        except (OSError, TypeError, ValueError) as error:
            raise ValueError(
                f"模拟账户状态保存失败：{error}"
            ) from error

        finally:
            if temp_path is not None and temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass

    def _load_state(self, payload=None):
        """加载并严格校验持久化账户状态，异常时拒绝启动。"""
        if payload is None:
            self._validate_state_file_path()
            try:
                with self.state_file.open("r", encoding="utf-8") as file:
                    payload = json.load(
                        file,
                        parse_constant=_reject_json_constant,
                    )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
                raise ValueError(
                    f"模拟账户状态文件无法读取：{error}"
                ) from error

        if not isinstance(payload, dict) or payload.get("version") != 1:
            raise ValueError("模拟账户状态文件版本或格式无效")

        for key, expected in (
            ("initial_balance", self.initial_balance),
            ("fee_rate", self.fee_rate),
            ("slippage_rate", self.slippage_rate),
            ("max_daily_loss_percent", self.max_daily_loss_percent),
            ("cooldown_seconds", self.cooldown_seconds),
        ):
            stored = payload.get(
                key,
                expected if key == "cooldown_seconds" else None,
            )
            if (
                not _valid_number(stored)
                or not math.isclose(
                    float(stored),
                    expected,
                    rel_tol=0,
                    abs_tol=1e-12,
                )
            ):
                raise ValueError(
                    f"状态文件中的{key}与当前账户配置不一致"
                )

        stored_allow_short = payload.get("allow_short", False)
        if (
            not isinstance(stored_allow_short, bool)
            or stored_allow_short is not self.allow_short
        ):
            raise ValueError(
                "状态文件中的做空开关与当前账户配置不一致"
            )

        stored_consecutive_limit = payload.get(
            "max_consecutive_losses"
        )
        if (
            isinstance(stored_consecutive_limit, bool)
            or not isinstance(stored_consecutive_limit, int)
            or stored_consecutive_limit != self.max_consecutive_losses
        ):
            raise ValueError(
                "状态文件中的连续亏损限制与当前账户配置不一致"
            )

        balance = payload.get("balance")
        bankrupt = payload.get("bankrupt", False)
        if (
            not _valid_number(balance)
            or not isinstance(bankrupt, bool)
            or (balance < 0 and not bankrupt)
            or (bankrupt and balance >= 0)
        ):
            raise ValueError("持久化账户余额或破产标记无效")
        balance = float(balance)

        history = payload.get("history")
        if not isinstance(history, list) or not all(
            isinstance(item, dict) for item in history
        ):
            raise ValueError("持久化交易历史格式无效")
        _validate_json_values(history)

        raw_position = payload.get("position")
        position = None

        if raw_position is not None:
            if not isinstance(raw_position, dict):
                raise ValueError("持久化持仓格式无效")

            try:
                position = Position(**raw_position)
            except (TypeError, ValueError):
                raise ValueError("持久化持仓字段无效") from None

            if (
                not isinstance(position.position_id, str)
                or not position.position_id.strip()
                or not isinstance(position.symbol, str)
                or not position.symbol
                or position.symbol != position.symbol.upper()
                or position.side not in ("long", "short")
                or not isinstance(position.is_altcoin, bool)
                or (
                    position.entry_order_id is not None
                    and (
                        not isinstance(position.entry_order_id, str)
                        or not position.entry_order_id.strip()
                    )
                )
                or (
                    position.close_order_id is not None
                    and (
                        not isinstance(position.close_order_id, str)
                        or not position.close_order_id.strip()
                    )
                )
            ):
                raise ValueError("持久化持仓信息无效")

            anchor_version = position.funding_ledger_version_at_open
            anchor_cashflow = position.cumulative_funding_cashflow_at_open
            if (anchor_version is None) != (anchor_cashflow is None):
                raise ValueError("持久化持仓资金费开仓锚点不完整")
            if anchor_version is not None:
                try:
                    anchor_amount = float(anchor_cashflow)
                except (TypeError, ValueError, OverflowError):
                    raise ValueError("持久化持仓资金费开仓金额无效") from None
                if (
                    isinstance(anchor_version, bool)
                    or not isinstance(anchor_version, int)
                    or anchor_version < 0
                    or not isinstance(anchor_cashflow, str)
                    or not math.isfinite(anchor_amount)
                ):
                    raise ValueError("持久化持仓资金费开仓锚点无效")

            numeric_values = (
                position.quantity,
                position.entry_price,
                position.stop_loss,
                position.entry_fee,
                position.entry_reference_price,
                position.entry_slippage,
                position.realized_gross_pnl,
                position.realized_quantity,
                position.realized_entry_fee,
                position.realized_exit_fee,
                position.realized_entry_slippage,
                position.realized_exit_slippage,
                position.close_order_filled_quantity,
            )
            if not all(_valid_number(value) for value in numeric_values):
                raise ValueError("持久化持仓包含无效数字")

            if (
                position.take_profit is not None
                and (
                    not _valid_number(position.take_profit)
                    or position.take_profit <= 0
                )
            ):
                raise ValueError("持久化止盈价格无效")

            if (
                position.quantity <= 0
                or position.entry_price <= 0
                or position.stop_loss <= 0
                or position.entry_fee < 0
                or position.entry_reference_price <= 0
                or position.entry_slippage < 0
                or position.realized_quantity < 0
                or position.realized_entry_fee < 0
                or position.realized_exit_fee < 0
                or position.realized_entry_slippage < 0
                or position.realized_exit_slippage < 0
                or position.close_order_filled_quantity < 0
                or (
                    position.close_order_id is None
                    and position.close_order_filled_quantity != 0
                )
                or (
                    position.side == "long"
                    and position.stop_loss >= position.entry_price
                )
                or (
                    position.side == "short"
                    and position.stop_loss <= position.entry_price
                )
                or (
                    position.take_profit is not None
                    and position.side == "long"
                    and position.take_profit <= position.entry_price
                )
                or (
                    position.take_profit is not None
                    and position.side == "short"
                    and position.take_profit >= position.entry_price
                )
            ):
                raise ValueError("持久化持仓价格或数量关系无效")

            # 文件即使是合法JSON，也不能默认其中的仓位和费用可信。
            # 用当前账户配置重新核验开仓成交价、手续费、仓位上限和风险预算。
            expected_entry_price = position.entry_reference_price * (
                1 + self.slippage_rate
                if position.side == "long"
                else 1 - self.slippage_rate
            )
            expected_entry_fee = (
                position.entry_price
                * position.quantity
                * self.fee_rate
            )
            expected_entry_slippage = (
                abs(
                    position.entry_price
                    - position.entry_reference_price
                )
                * position.quantity
            )
            pre_entry_balance = balance + position.entry_fee
            position_notional = (
                position.entry_price * position.quantity
            )

            if not all(
                _valid_number(value)
                for value in (
                    expected_entry_price,
                    expected_entry_fee,
                    expected_entry_slippage,
                    pre_entry_balance,
                    position_notional,
                )
            ):
                raise ValueError("持久化持仓金额计算异常")

            if (
                not math.isclose(
                    position.entry_price,
                    expected_entry_price,
                    rel_tol=1e-8,
                    abs_tol=1e-8,
                )
                or not math.isclose(
                    position.entry_fee,
                    expected_entry_fee,
                    rel_tol=1e-8,
                    abs_tol=1e-8,
                )
                or not math.isclose(
                    position.entry_slippage,
                    expected_entry_slippage,
                    rel_tol=1e-8,
                    abs_tol=1e-8,
                )
                or pre_entry_balance <= 0
            ):
                raise ValueError("持久化持仓成交价格或费用不一致")

            position_limit = pre_entry_balance * (
                MAX_ALTCOIN_POSITION_PERCENT
                if position.is_altcoin
                else MAX_POSITION_PERCENT
            )
            if position_notional > position_limit + 1e-8:
                raise ValueError("持久化持仓超过账户仓位上限")

            if position.side == "long":
                stop_execution_price = (
                    position.stop_loss * (1 - self.slippage_rate)
                )
                gross_risk = (
                    position.entry_price - stop_execution_price
                ) * position.quantity
            else:
                stop_execution_price = (
                    position.stop_loss * (1 + self.slippage_rate)
                )
                gross_risk = (
                    stop_execution_price - position.entry_price
                ) * position.quantity

            total_risk = (
                gross_risk
                + position.entry_fee
                + stop_execution_price
                * position.quantity
                * self.fee_rate
            )
            risk_limit = pre_entry_balance * (
                MAX_ALTCOIN_RISK_PERCENT
                if position.is_altcoin
                else MAX_RISK_PERCENT
            )
            if (
                not _valid_number(total_risk)
                or total_risk <= 0
                or total_risk > risk_limit + 1e-8
            ):
                raise ValueError("持久化持仓超过单笔风险上限")

        funding_reconciliation_required = False
        funding_cashflow_total = 0.0
        if self.state_store is not None:
            verifier = getattr(
                self.state_store, "verify_funding_history_anchors", None
            )
            if not callable(verifier):
                raise RuntimeError("Paper state_store缺少资金费历史锚点验证能力")
            verification = verifier(
                self.account_key,
                {
                    "history": history,
                    "position": asdict(position) if position is not None else None,
                },
            )
            if (
                not isinstance(verification, dict)
                or verification.get("status") not in {
                    "healthy", "reconciliation_required",
                }
            ):
                raise RuntimeError("Paper资金费历史锚点验证返回无效结果")
            funding_reconciliation_required = (
                verification["status"] == "reconciliation_required"
            )
            try:
                funding_cashflow_total = float(verification["cumulative_cashflow"])
            except (KeyError, TypeError, ValueError, OverflowError):
                raise RuntimeError("无法验证Paper账户累计资金费现金流") from None
            if not math.isfinite(funding_cashflow_total):
                raise RuntimeError("Paper账户累计资金费现金流非有限值")

        # 交易历史、账户余额和当前持仓必须能相互核对。
        # 资金费按账户级账本前缀纳入余额公式；未对账历史不用于推断单笔余额。
        cumulative_net_pnl = 0.0
        history_tolerance = max(
            1e-6,
            (len(history) + 1) * 1e-8,
        )

        for index, trade in enumerate(history):
            open_version = trade.get("funding_ledger_version_at_open")
            open_cashflow = trade.get("cumulative_funding_cashflow_at_open")
            close_version = trade.get("funding_ledger_version_at_close")
            close_cashflow = trade.get("cumulative_funding_cashflow_at_close")
            close_event_id = trade.get("close_fill_event_id")
            close_time_basis = trade.get("close_fill_time_basis")
            if (open_version is None) != (open_cashflow is None):
                raise ValueError(f"第{index + 1}笔持久化交易开仓资金费锚点不完整")
            if open_version is not None:
                try:
                    open_amount = float(open_cashflow)
                except (TypeError, ValueError, OverflowError):
                    raise ValueError(f"第{index + 1}笔持久化交易开仓资金费金额无效") from None
                if (
                    isinstance(open_version, bool)
                    or not isinstance(open_version, int)
                    or open_version < 0
                    or not isinstance(open_cashflow, str)
                    or not math.isfinite(open_amount)
                ):
                    raise ValueError(f"第{index + 1}笔持久化交易开仓资金费锚点无效")
            close_fields = (
                close_version, close_cashflow, close_event_id, close_time_basis,
            )
            if any(value is not None for value in close_fields):
                if (
                    open_version is None
                    or any(value is None for value in close_fields)
                    or isinstance(close_version, bool)
                    or not isinstance(close_version, int)
                    or close_version < open_version
                    or not isinstance(close_cashflow, str)
                    or not isinstance(close_event_id, str)
                    or not close_event_id.strip()
                    or close_time_basis != "paper_engine_event_time_seconds"
                ):
                    raise ValueError(f"第{index + 1}笔持久化交易平仓资金费锚点无效")
                try:
                    close_amount = float(close_cashflow)
                except (TypeError, ValueError, OverflowError):
                    raise ValueError(f"第{index + 1}笔持久化交易平仓资金费金额无效") from None
                if not math.isfinite(close_amount):
                    raise ValueError(f"第{index + 1}笔持久化交易平仓资金费金额非有限值")

            accounting_fields = (
                "gross_pnl",
                "entry_fee",
                "exit_fee",
                "fees",
                "net_pnl",
                "balance",
            )
            if not all(
                _valid_number(trade.get(field))
                for field in accounting_fields
            ):
                raise ValueError(
                    f"第{index + 1}笔持久化交易缺少有效结算字段"
                )

            gross_pnl = float(trade["gross_pnl"])
            entry_fee = float(trade["entry_fee"])
            exit_fee = float(trade["exit_fee"])
            fees = float(trade["fees"])
            net_pnl = float(trade["net_pnl"])
            recorded_balance = float(trade["balance"])

            if (
                entry_fee < 0
                or exit_fee < 0
                or fees < 0
                or not math.isclose(
                    fees,
                    entry_fee + exit_fee,
                    rel_tol=1e-8,
                    abs_tol=history_tolerance,
                )
                or not math.isclose(
                    net_pnl,
                    gross_pnl - fees,
                    rel_tol=1e-8,
                    abs_tol=history_tolerance,
                )
            ):
                raise ValueError(
                    f"第{index + 1}笔持久化交易盈亏或费用不一致"
                )

            try:
                cumulative_net_pnl = math.fsum(
                    (cumulative_net_pnl, net_pnl)
                )
            except (OverflowError, ValueError):
                raise ValueError("持久化交易历史累计盈亏异常") from None

            trade_funding_cashflow = (
                float(close_cashflow) if close_version is not None else 0.0
            )
            expected_trade_balance = (
                self.initial_balance + cumulative_net_pnl + trade_funding_cashflow
            )
            if (
                not _valid_number(expected_trade_balance)
                or (
                    not funding_reconciliation_required
                    and not math.isclose(
                        recorded_balance,
                        expected_trade_balance,
                        rel_tol=1e-8,
                        abs_tol=history_tolerance,
                    )
                )
            ):
                raise ValueError(
                    f"第{index + 1}笔持久化交易余额与历史盈亏不一致"
                )

        expected_account_balance = (
            self.initial_balance
            + cumulative_net_pnl
            + funding_cashflow_total
            + (position.realized_gross_pnl if position is not None else 0.0)
            - (position.realized_exit_fee if position is not None else 0.0)
            - (position.realized_entry_fee if position is not None else 0.0)
            - (position.entry_fee if position is not None else 0.0)
        )
        if (
            not _valid_number(expected_account_balance)
            or not math.isclose(
                balance,
                expected_account_balance,
                rel_tol=1e-8,
                abs_tol=history_tolerance,
            )
        ):
            raise ValueError("持久化账户余额与交易历史或当前持仓不一致")

        last_stop_loss_timestamp = payload.get(
            "last_stop_loss_timestamp"
        )
        if last_stop_loss_timestamp is not None:
            if (
                not _valid_number(last_stop_loss_timestamp)
                or last_stop_loss_timestamp < 0
            ):
                raise ValueError("持久化止损时间无效")
            last_stop_loss_timestamp = float(
                last_stop_loss_timestamp
            )

        risk_state = payload.get("account_risk")
        self.account_risk_manager.restore(risk_state)

        self.last_stop_loss_timestamp = last_stop_loss_timestamp
        self.balance = balance
        self.bankrupt = bankrupt
        self.history = history
        self.position = position
        self.funding_reconciliation_required = funding_reconciliation_required

    @_synchronized
    def refresh_from_store(self):
        """显式从持久化快照刷新本实例；不自动处理活动订单。"""
        if self.state_store is None:
            raise RuntimeError("当前PaperTrader未配置SQLite state_store")
        snapshot = self.state_store.load_account_snapshot(self.account_key)
        if snapshot is None:
            raise RuntimeError("模拟账户快照不存在，拒绝猜测账户状态")
        self._load_state(payload=snapshot["state"])
        self._state_version = snapshot["version"]
        return {
            "account_key": self.account_key,
            "account_version": self._state_version,
            "balance": self.balance,
            "position": self.position,
            "bankrupt": self.bankrupt,
            "funding_reconciliation_required": self.funding_reconciliation_required,
        }

    @_synchronized
    def _restore_replayed_account_snapshot(self, replay):
        """将幂等成交对应的一致性账户快照同步到当前PaperTrader worker。"""
        version = replay.get("account_version")
        state = replay.get("account_state")
        if (
            isinstance(version, bool)
            or not isinstance(version, int)
            or version < 1
            or not isinstance(state, dict)
        ):
            raise RuntimeError("重复成交缺少有效账户快照及版本，需要人工对账")
        # get_fill_event_replay在同一SQLite只读事务中读取事件、订单和账户快照。
        self._load_state(payload=state)
        self._state_version = version

    def apply_partial_open_fill(
        self, order_id, fill_quantity, fill_price, *,
        expected_order_version, event_id, stop_loss,
        is_altcoin=False, short_approved=False, take_profit=None, event_time=None,
    ):
        """将一笔开仓增量成交原子计入模拟账户；仅支持共享SQLite账本。"""
        if self.state_store is None or not callable(
            getattr(self.state_store, "commit_account_partial_fill", None)
        ):
            raise RuntimeError("部分成交开仓要求配置支持原子增量成交的SQLite state_store")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 无效")
        if not _valid_number(fill_quantity) or fill_quantity <= 0:
            raise ValueError("增量成交数量必须是有限正数")
        if not _valid_number(fill_price) or fill_price <= 0:
            raise ValueError("增量成交价格必须是有限正数")
        if not _valid_number(stop_loss) or stop_loss <= 0:
            raise ValueError("止损价格必须是有限正数")
        if not isinstance(is_altcoin, bool) or not isinstance(short_approved, bool):
            raise ValueError("山寨币和做空审核标记必须是布尔值")
        if take_profit is not None and (
            not _valid_number(take_profit) or take_profit <= 0
        ):
            raise ValueError("止盈价格必须是有限正数")
        if event_time is not None and (
            not _valid_number(event_time) or event_time < 0
        ):
            raise ValueError("成交事件时间无效")

        order = self.state_store.get_order_for_account(self.account_key, order_id)
        if order is None:
            raise KeyError(f"订单不存在：{order_id}")
        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            raise ValueError("订单状态不允许增加开仓成交")
        if order.side not in {"BUY", "SELL"}:
            raise ValueError("订单方向无效")
        side = "long" if order.side == "BUY" else "short"
        if side == "short" and not self.allow_short:
            raise ValueError("普通模拟账户默认禁止做空")
        if side == "short" and not short_approved:
            raise ValueError("做空增量成交未通过专项审核")

        quantity = float(fill_quantity)
        reference_price = float(fill_price)
        stop = float(stop_loss)
        if side == "long":
            if stop >= reference_price:
                raise ValueError("多单止损必须低于成交参考价格")
            execution_price = reference_price * (1 + self.slippage_rate)
            stop_execution_price = stop * (1 - self.slippage_rate)
            decision = "LONG"
        else:
            if stop <= reference_price:
                raise ValueError("空单止损必须高于成交参考价格")
            execution_price = reference_price * (1 - self.slippage_rate)
            stop_execution_price = stop * (1 + self.slippage_rate)
            decision = "SHORT"
        if not all(_valid_number(v) and v > 0 for v in (execution_price, stop_execution_price)):
            raise ValueError("滑点后的成交或止损价格无效")
        if take_profit is not None:
            take_profit = float(take_profit)
            if (side == "long" and take_profit <= execution_price) or (
                side == "short" and take_profit >= execution_price
            ):
                raise ValueError("止盈方向与滑点后的成交价格不匹配")

        fill_fee = execution_price * quantity * self.fee_rate
        replay = self.state_store.get_fill_event_replay(
            self.account_key, order_id, quantity, execution_price, event_id,
            fill_fee=fill_fee,
        )
        if replay is not None:
            self._restore_replayed_account_snapshot(replay)
            return {
                "status": "duplicate", "order": replay["order"],
                "position": self.position, "balance": self.balance,
                "account_version": replay["account_version"],
            }
        current = self.position
        if current is None:
            if order.filled_quantity > 0:
                raise RuntimeError("订单已有成交但账户快照没有对应持仓，需要人工对账")
            previous_quantity = 0.0
            previous_notional = 0.0
            previous_reference_notional = 0.0
            previous_entry_fee = 0.0
            previous_entry_slippage = 0.0
        else:
            if current.entry_order_id != order_id:
                raise ValueError("当前持仓不属于该开仓订单，拒绝叠加成交")
            if (
                current.symbol != order.symbol
                or current.side != side
                or current.is_altcoin is not is_altcoin
                or not math.isclose(current.stop_loss, stop, rel_tol=0, abs_tol=1e-12)
                or current.take_profit != take_profit
            ):
                raise ValueError("增量开仓参数与已有订单持仓不一致")
            if not math.isclose(current.quantity, order.filled_quantity, rel_tol=1e-9, abs_tol=1e-12):
                raise RuntimeError("账户持仓数量与订单累计成交量不一致，需要人工对账")
            previous_quantity = current.quantity
            previous_notional = current.entry_price * current.quantity
            previous_reference_notional = current.entry_reference_price * current.quantity
            previous_entry_fee = current.entry_fee
            previous_entry_slippage = current.entry_slippage

        if order.filled_quantity + quantity > order.quantity + 1e-12:
            raise ValueError("增量成交数量超过订单剩余数量")
        if current is None and (
            self.cooldown_seconds > 0
            and self.last_stop_loss_timestamp is not None
            and time.time() - self.last_stop_loss_timestamp < self.cooldown_seconds
        ):
            raise ValueError("止损后观察冷却期尚未结束，禁止新开仓")
        risk_equity = (
            self.balance
            if current is None
            else self._estimate_liquidation_equity(
                self.balance, current, reference_price,
            )
        )
        account_risk = self.account_risk_manager.can_open(
            risk_equity, has_open_position=current is not None,
        )
        if not account_risk["allowed"]:
            raise ValueError(account_risk["reason"])

        new_quantity = previous_quantity + quantity
        new_notional = previous_notional + execution_price * quantity
        average_entry = new_notional / new_quantity
        average_reference = (previous_reference_notional + reference_price * quantity) / new_quantity
        new_entry_fee = previous_entry_fee + fill_fee
        fill_slippage = abs(execution_price - reference_price) * quantity
        new_entry_slippage = previous_entry_slippage + fill_slippage
        new_balance = self.balance - fill_fee
        if not _valid_number(new_balance) or new_balance < 0:
            raise ValueError("账户余额不足以支付增量开仓手续费")

        position_limit = self.balance * MAX_POSITION_RATIO
        if is_altcoin:
            position_limit = min(position_limit, self.balance * MAX_ALTCOIN_POSITION_RATIO)
        if new_notional > position_limit + 1e-12:
            raise ValueError("累计成交仓位超过账户允许的最大限制")

        gross_risk = (
            (average_entry - stop_execution_price) * new_quantity
            if side == "long"
            else (stop_execution_price - average_entry) * new_quantity
        )
        estimated_exit_fee = stop_execution_price * new_quantity * self.fee_rate
        risk_amount = gross_risk + new_entry_fee + estimated_exit_fee
        planned_gross_risk = (
            (execution_price - stop_execution_price) * order.quantity
            if side == "long"
            else (stop_execution_price - execution_price) * order.quantity
        )
        planned_risk = (
            planned_gross_risk
            + execution_price * order.quantity * self.fee_rate
            + stop_execution_price * order.quantity * self.fee_rate
        )
        if not _valid_number(planned_risk) or planned_risk <= 0:
            raise ValueError("完整开仓订单的风险预算无效")
        if current is None:
            if self.account_risk_manager.consecutive_losses > 0:
                guard = evaluate_risk_increase(
                    action="new_trade",
                    current_notional=0.0,
                    proposed_notional=execution_price * order.quantity,
                    current_stop_risk=0.0,
                    proposed_stop_risk=planned_risk,
                    consecutive_losses=self.account_risk_manager.consecutive_losses,
                    max_consecutive_losses=self.account_risk_manager.max_consecutive_losses,
                    previous_trade_risk=self.account_risk_manager.last_approved_trade_risk,
                    proposed_trade_risk=planned_risk,
                )
                if not guard["allowed"]:
                    raise ValueError(
                        "连续亏损后的完整订单风险限制拒绝成交："
                        + ",".join(guard["breaches"])
                    )
            approved_risk_limit = planned_risk
        else:
            approved_risk_limit = self.account_risk_manager.last_approved_trade_risk
            if approved_risk_limit is None or risk_amount > approved_risk_limit + 1e-9:
                raise ValueError("累计部分成交将超过已批准订单风险预算，拒绝成交")
        audit = check_trade_permission(
            decision=decision, current_position=False,
            entry_price=average_entry, stop_loss=stop_execution_price,
            risk_amount=risk_amount, account_balance=self.balance,
            is_altcoin=is_altcoin, short_approved=short_approved,
        )
        if not audit["allowed"]:
            raise ValueError(audit["reason"])

        new_position = Position(
            symbol=order.symbol, side=side, quantity=new_quantity,
            entry_price=average_entry, stop_loss=stop,
            entry_fee=new_entry_fee, entry_reference_price=average_reference,
            entry_slippage=new_entry_slippage, is_altcoin=is_altcoin,
            take_profit=take_profit, entry_order_id=order_id,
        )
        previous_risk_state = self.account_risk_manager.snapshot()
        try:
            self.account_risk_manager.last_approved_trade_risk = (
                risk_amount
                if order.filled_quantity + quantity >= order.quantity - 1e-12
                else approved_risk_limit
            )
            self.account_risk_manager.record_equity(
                self._estimate_liquidation_equity(
                    new_balance, new_position, reference_price,
                ),
                has_open_position=True,
                position_opened_now=current is None,
            )
            result = self._persist_state(
                balance=new_balance, position=new_position,
                paper_order_id=order_id, paper_order_version=expected_order_version,
                paper_order_event_id=event_id,
                paper_order_partial_fill_quantity=quantity,
                paper_order_partial_fill_price=execution_price,
                paper_order_partial_fill_fee=fill_fee,
                paper_order_event_time=event_time,
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            raise
        if result and result.get("idempotent_replay"):
            return {
                "status": "duplicate", "order": result["order"],
                "position": self.position, "balance": self.balance,
            }
        self.balance = new_balance
        self.position = new_position
        return {
            "status": "partially_filled" if result["order"].status != "FILLED" else "filled",
            "order": result["order"], "position": new_position,
            "balance": new_balance, "fill_quantity": quantity,
            "fill_price": execution_price, "fee": fill_fee,
            "slippage": fill_slippage,
        }

    @_synchronized
    def apply_partial_pyramid_add_fill(
        self, order_id, fill_quantity, fill_price, *,
        expected_order_version, event_id, unified_pyramid_ledger,
        unified_pyramid_fill, event_time=None,
    ):
        """Commit a pyramid-add paper fill with its unified risk fill in one SQLite transaction."""
        if self.state_store is None or not callable(
            getattr(self.state_store, "commit_account_partial_fill", None)
        ):
            raise RuntimeError("pyramid add requires the shared SQLite paper state store")
        if self.position is None:
            raise ValueError("pyramid add requires an existing open paper position")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id invalid")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id invalid")
        if not _valid_number(fill_quantity) or fill_quantity <= 0:
            raise ValueError("fill_quantity must be finite and positive")
        if not _valid_number(fill_price) or fill_price <= 0:
            raise ValueError("fill_price must be finite and positive")
        if isinstance(expected_order_version, bool) or not isinstance(expected_order_version, int) or expected_order_version < 0:
            raise ValueError("expected_order_version invalid")
        if not isinstance(unified_pyramid_fill, dict):
            raise ValueError("unified_pyramid_fill must be a mapping")
        if event_time is None:
            timestamp = time.time()
        elif not _valid_number(event_time) or event_time < 0:
            raise ValueError("event_time invalid")
        else:
            timestamp = float(event_time)

        order = self.state_store.get_order_for_account(self.account_key, order_id)
        if order is None:
            raise KeyError("pyramid add order missing or not owned by account")
        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            raise ValueError("pyramid add order status does not accept fills")
        intent_record = self.state_store.get_order_intent(self.account_key, order_id)
        if intent_record is None or intent_record["intent_type"] != "OPEN":
            raise ValueError("pyramid add requires an immutable OPEN intent")
        intent = intent_record["payload"]
        current = self.position
        if intent.get("pyramid_add") is not True:
            raise ValueError("order intent is not explicitly marked pyramid_add")
        if (
            intent.get("position_identity") != current.position_id
            or intent.get("pyramid_intent_id") != unified_pyramid_fill.get("intent_id")
            or intent.get("symbol") != current.symbol
            or intent.get("side") != current.side
            or order.symbol != current.symbol
            or order.side != ("BUY" if current.side == "long" else "SELL")
        ):
            raise ValueError("pyramid add order is not bound to the current position and intent")
        if current.side == "short" and (
            not self.allow_short or intent.get("short_approved") is not True
        ):
            raise ValueError("short pyramid add is not approved")
        if (
            isinstance(expected_order_version, bool)
            or order.version != expected_order_version
        ):
            raise RuntimeError("paper pyramid order version is stale")

        quantity = float(fill_quantity)
        reference_price = float(fill_price)
        execution_price = reference_price * (
            1 + self.slippage_rate if order.side == "BUY"
            else 1 - self.slippage_rate
        )
        stop = float(intent.get("stop_loss", 0))
        if not _valid_number(stop) or stop <= 0:
            raise ValueError("pyramid add intent stop_loss invalid")
        if current.side == "long":
            if stop <= current.stop_loss or stop >= execution_price:
                raise ValueError("long pyramid stop must tighten above prior stop and below fill")
            stop_execution_price = stop * (1 - self.slippage_rate)
        else:
            if stop >= current.stop_loss or stop <= execution_price:
                raise ValueError("short pyramid stop must tighten below prior stop and above fill")
            stop_execution_price = stop * (1 + self.slippage_rate)

        if order.filled_quantity + quantity > order.quantity + 1e-12:
            raise ValueError("pyramid add fill exceeds order remaining quantity")
        old_notional = current.entry_price * current.quantity
        added_notional = execution_price * quantity
        new_quantity = current.quantity + quantity
        average_entry = (old_notional + added_notional) / new_quantity
        average_reference = (
            current.entry_reference_price * current.quantity
            + reference_price * quantity
        ) / new_quantity
        fill_fee = execution_price * quantity * self.fee_rate
        fill_slippage = abs(execution_price - reference_price) * quantity
        new_entry_fee = current.entry_fee + fill_fee
        new_entry_slippage = current.entry_slippage + fill_slippage
        new_balance = self.balance - fill_fee
        if not _valid_number(new_balance) or new_balance < 0:
            raise ValueError("paper account lacks cash for pyramid fill fee")

        position_risk = unified_pyramid_ledger.get_position(current.position_id)
        if position_risk is None:
            raise ValueError("pyramid position is not registered in unified risk ledger")
        risk_payload = position_risk["risk_position"]
        if risk_payload.get("quote_currency") != "USDT":
            raise ValueError("PaperTrader pyramid bridge currently requires USDT-quoted positions")
        fx_rate = risk_payload.get("quote_to_base_rate")
        if not _valid_number(fx_rate) or fx_rate <= 0:
            raise ValueError("unified pyramid position has invalid base-currency FX rate")
        if (
            position_risk.get("symbol") != current.symbol
            or position_risk.get("side") != current.side
            or not math.isclose(position_risk.get("quantity", -1), current.quantity, rel_tol=1e-9, abs_tol=1e-12)
            or not math.isclose(position_risk.get("average_entry_price", -1), current.entry_price, rel_tol=1e-9, abs_tol=1e-12)
            or not math.isclose(position_risk.get("stop_price", -1), current.stop_loss, rel_tol=1e-9, abs_tol=1e-12)
        ):
            raise RuntimeError("paper position and unified risk position diverged; reconcile before pyramid add")

        fill_args = {
            "position_id": current.position_id,
            "intent_id": intent["pyramid_intent_id"],
            "intent_complete": math.isclose(
                order.filled_quantity + quantity, order.quantity,
                rel_tol=1e-9, abs_tol=1e-12,
            ),
            "event_id": event_id,
            "fill_id": event_id,
            "quantity": quantity,
            "price": execution_price,
            "mark_price": unified_pyramid_fill.get("mark_price"),
            "mark_time_ms": unified_pyramid_fill.get("mark_time_ms"),
            "proposed_stop_price": stop,
            "fee_quote": fill_fee,
            "accrued_costs_quote": (
                current.entry_fee + current.entry_slippage
                + new_entry_fee + new_entry_slippage
                - current.entry_fee - current.entry_slippage
            ),
            "margin_increment_base": added_notional * float(fx_rate),
            "account_equity_base": unified_pyramid_fill.get("account_equity_base"),
            "expected_version": unified_pyramid_fill.get("expected_version"),
            "portfolio_snapshot_id": unified_pyramid_fill.get("portfolio_snapshot_id"),
        }
        if "now_ms" in unified_pyramid_fill:
            fill_args["now_ms"] = unified_pyramid_fill["now_ms"]
        new_position = Position(**{
            **asdict(current),
            "quantity": new_quantity,
            "entry_price": average_entry,
            "stop_loss": stop,
            "entry_fee": new_entry_fee,
            "entry_reference_price": average_reference,
            "entry_slippage": new_entry_slippage,
        })
        risk_amount = (
            abs(average_entry - stop_execution_price) * new_quantity
            + new_entry_fee
            + stop_execution_price * new_quantity * self.fee_rate
        )
        approved_risk = self.account_risk_manager.last_approved_trade_risk
        if approved_risk is None or risk_amount > approved_risk + 1e-9:
            raise ValueError("paper account pyramid stop risk exceeds its previously approved risk")
        previous_risk_state = self.account_risk_manager.snapshot()
        try:
            self.account_risk_manager.last_approved_trade_risk = risk_amount
            self.account_risk_manager.record_equity(
                self._estimate_liquidation_equity(
                    new_balance, new_position, reference_price,
                ),
                has_open_position=True,
            )
            result = self._persist_state(
                balance=new_balance,
                position=new_position,
                paper_order_id=order_id,
                paper_order_version=expected_order_version,
                paper_order_event_id=event_id,
                paper_order_partial_fill_quantity=quantity,
                paper_order_partial_fill_price=execution_price,
                paper_order_event_time=timestamp,
                unified_pyramid_ledger=unified_pyramid_ledger,
                unified_pyramid_fill=fill_args,
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            raise
        if result and result.get("idempotent_replay"):
            return {
                "status": "duplicate", "order": result["order"],
                "position": self.position, "balance": self.balance,
            }
        self.balance = new_balance
        self.position = new_position
        return {
            "status": "partially_filled" if result["order"].status != "FILLED" else "filled",
            "order": result["order"], "position": new_position,
            "balance": new_balance, "fill_quantity": quantity,
            "fill_price": execution_price, "fee": fill_fee,
            "slippage": fill_slippage,
            "unified_pyramid": result.get("unified_pyramid"),
        }

    @_synchronized
    def apply_partial_close_fill(
        self, order_id, fill_quantity, fill_price, *,
        expected_order_version, event_id, reason="manual", event_time=None,
    ):
        """将一笔部分平仓成交与账户快照、订单事件原子提交。"""
        if self.state_store is None or not callable(
            getattr(self.state_store, "commit_account_partial_fill", None)
        ):
            raise RuntimeError("部分平仓要求配置支持原子增量成交的SQLite state_store")
        if not isinstance(order_id, str) or not order_id.strip():
            raise ValueError("order_id 无效")
        if not isinstance(event_id, str) or not event_id.strip():
            raise ValueError("event_id 无效")
        if not _valid_number(fill_quantity) or fill_quantity <= 0:
            raise ValueError("平仓增量数量必须是有限正数")
        if not _valid_number(fill_price) or fill_price <= 0:
            raise ValueError("平仓成交价格必须是有限正数")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("平仓原因无效")
        if event_time is not None and (
            not _valid_number(event_time) or event_time < 0
        ):
            raise ValueError("成交事件时间无效")

        order = self.state_store.get_order_for_account(self.account_key, order_id)
        if order is None:
            raise KeyError(f"平仓订单不存在：{order_id}")
        quantity = float(fill_quantity)
        reference_price = float(fill_price)
        execution_price = reference_price * (
            1 - self.slippage_rate if order.side == "SELL"
            else 1 + self.slippage_rate
        )
        exit_fee_increment = execution_price * quantity * self.fee_rate
        replay = self.state_store.get_fill_event_replay(
            self.account_key, order_id, quantity, execution_price, event_id,
            fill_fee=exit_fee_increment,
        )
        if replay is not None:
            self._restore_replayed_account_snapshot(replay)
            return {
                "status": "duplicate", "order": replay["order"],
                "position": self.position, "balance": self.balance,
                "account_version": replay["account_version"],
            }
        p = self.position
        if p is None:
            raise ValueError("当前没有可平仓持仓")
        if p.close_order_id != order_id:
            raise RuntimeError("平仓订单未绑定当前持仓，需要人工对账")
        if order.symbol != p.symbol:
            raise ValueError("平仓订单交易对与当前持仓不一致")
        expected_side = "SELL" if p.side == "long" else "BUY"
        if order.side != expected_side:
            raise ValueError("平仓订单方向与持仓方向不匹配")
        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            raise ValueError("平仓订单状态不允许新增成交")
        if not math.isclose(
            order.filled_quantity, p.close_order_filled_quantity,
            rel_tol=1e-9, abs_tol=1e-12,
        ):
            raise RuntimeError("平仓订单累计成交量与持仓快照不一致，需要人工对账")
        if quantity > p.quantity and not math.isclose(
            quantity, p.quantity, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("平仓成交数量超过当前剩余持仓")
        if order.filled_quantity + quantity > order.quantity and not math.isclose(
            order.filled_quantity + quantity, order.quantity,
            rel_tol=1e-9, abs_tol=1e-12,
        ):
            raise ValueError("平仓成交数量超过订单剩余数量")

        if not _valid_number(execution_price) or execution_price <= 0:
            raise ValueError("滑点后的平仓价格无效")
        gross_increment = (
            (execution_price - p.entry_price) * quantity
            if p.side == "long"
            else (p.entry_price - execution_price) * quantity
        )
        exit_slippage_increment = abs(execution_price - reference_price) * quantity
        ratio = quantity / p.quantity
        entry_fee_allocated = p.entry_fee if math.isclose(
            quantity, p.quantity, rel_tol=1e-9, abs_tol=1e-12
        ) else p.entry_fee * ratio
        entry_slippage_allocated = p.entry_slippage if math.isclose(
            quantity, p.quantity, rel_tol=1e-9, abs_tol=1e-12
        ) else p.entry_slippage * ratio
        remaining_quantity = max(0.0, p.quantity - quantity)
        new_balance = self.balance + gross_increment - exit_fee_increment
        calculated = (
            gross_increment, exit_fee_increment, exit_slippage_increment,
            entry_fee_allocated, entry_slippage_allocated, new_balance,
        )
        if not all(_valid_number(value) for value in calculated):
            raise ValueError("部分平仓计算结果异常")
        if new_balance < 0:
            # 允许极端跳空导致负权益，但必须同步标记破产并禁止后续开仓。
            new_bankrupt = True
        else:
            new_bankrupt = False

        realized_gross = p.realized_gross_pnl + gross_increment
        realized_quantity = p.realized_quantity + quantity
        realized_entry_fee = p.realized_entry_fee + entry_fee_allocated
        realized_exit_fee = p.realized_exit_fee + exit_fee_increment
        realized_entry_slippage = p.realized_entry_slippage + entry_slippage_allocated
        realized_exit_slippage = p.realized_exit_slippage + exit_slippage_increment
        remaining_entry_fee = max(0.0, p.entry_fee - entry_fee_allocated)
        remaining_entry_slippage = max(0.0, p.entry_slippage - entry_slippage_allocated)

        order_after_fill = order.filled_quantity + quantity
        order_complete = math.isclose(
            order_after_fill, order.quantity, rel_tol=1e-9, abs_tol=1e-12
        )
        position_complete = remaining_quantity <= 1e-12
        if position_complete:
            new_position = None
        else:
            new_position = Position(
                **{
                    **asdict(p),
                    "quantity": remaining_quantity,
                    "entry_fee": remaining_entry_fee,
                    "entry_slippage": remaining_entry_slippage,
                    "realized_gross_pnl": realized_gross,
                    "realized_quantity": realized_quantity,
                    "realized_entry_fee": realized_entry_fee,
                    "realized_exit_fee": realized_exit_fee,
                    "realized_entry_slippage": realized_entry_slippage,
                    "realized_exit_slippage": realized_exit_slippage,
                    "close_order_id": None if order_complete else order_id,
                    "close_order_filled_quantity": 0.0 if order_complete else order_after_fill,
                }
            )

        history_item = None
        previous_risk_state = self.account_risk_manager.snapshot()
        previous_stop_loss_timestamp = self.last_stop_loss_timestamp
        if position_complete:
            total_entry_fee = realized_entry_fee
            total_exit_fee = realized_exit_fee
            total_gross = realized_gross
            total_fees = total_entry_fee + total_exit_fee
            total_net = total_gross - total_fees
            total_entry_slippage = realized_entry_slippage
            total_exit_slippage = realized_exit_slippage
            history_item = {
                "position_id": p.position_id,
                "entry_order_id": p.entry_order_id,
                "close_order_id": p.close_order_id,
                "funding_ledger_version_at_open": p.funding_ledger_version_at_open,
                "cumulative_funding_cashflow_at_open": p.cumulative_funding_cashflow_at_open,
                "symbol": p.symbol,
                "side": p.side,
                "quantity": p.quantity + p.realized_quantity,
                "entry_price": p.entry_price,
                "entry_reference_price": p.entry_reference_price,
                "exit_price": (
                    (p.entry_price * (p.quantity + p.realized_quantity) + realized_gross)
                    / (p.quantity + p.realized_quantity)
                    if p.side == "long"
                    else (p.entry_price * (p.quantity + p.realized_quantity) - realized_gross)
                    / (p.quantity + p.realized_quantity)
                ),
                "exit_reference_price": reference_price,
                "stop_loss": p.stop_loss,
                "take_profit": p.take_profit,
                "gross_pnl": round(total_gross, 8),
                "entry_fee": round(total_entry_fee, 8),
                "exit_fee": round(total_exit_fee, 8),
                "fees": round(total_fees, 8),
                "entry_slippage": round(total_entry_slippage, 8),
                "exit_slippage": round(total_exit_slippage, 8),
                "net_pnl": round(total_net, 8),
                "balance": round(new_balance, 8),
                "bankrupt": new_bankrupt,
                "reason": reason.strip(),
                "is_altcoin": p.is_altcoin,
            }
            self.account_risk_manager.record_trade(
                total_net, has_open_position=True,
            )
            if position_complete:
                closed_quantity = p.quantity + p.realized_quantity
                closed_entry_fee = p.entry_fee + p.realized_entry_fee
                stop_execution_price = p.stop_loss * (
                    1 - self.slippage_rate if p.side == "long"
                    else 1 + self.slippage_rate
                )
                closed_trade_risk = (
                    abs(p.entry_price - stop_execution_price) * closed_quantity
                    + closed_entry_fee
                    + stop_execution_price * closed_quantity * self.fee_rate
                )
                if not _valid_number(closed_trade_risk) or closed_trade_risk <= 0:
                    self.account_risk_manager.restore(previous_risk_state)
                    raise ValueError("已平仓交易的原始止损风险无效")
                self.account_risk_manager.last_approved_trade_risk = closed_trade_risk
            if reason.strip() == "stop_loss":
                self.last_stop_loss_timestamp = time.time()

        try:
            self.account_risk_manager.record_equity(
                self._estimate_liquidation_equity(
                    new_balance, new_position, reference_price,
                ),
                has_open_position=new_position is not None,
            )
            result = self._persist_state(
                balance=new_balance,
                position=new_position,
                history=[*self.history, history_item] if history_item is not None else self.history,
                bankrupt=new_bankrupt,
                paper_order_id=order_id,
                paper_order_version=expected_order_version,
                paper_order_event_id=event_id,
                paper_order_partial_fill_quantity=quantity,
                paper_order_partial_fill_price=execution_price,
                paper_order_partial_fill_fee=exit_fee_increment,
                paper_order_event_time=event_time,
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            self.last_stop_loss_timestamp = previous_stop_loss_timestamp
            raise

        if result and result.get("idempotent_replay"):
            return {
                "status": "duplicate", "order": result["order"],
                "position": self.position, "balance": self.balance,
            }
        self.balance = new_balance
        self.bankrupt = new_bankrupt
        self.position = new_position
        # A committed SQLite fill already reloaded the canonical snapshot,
        # including its final trade-history row. Do not append it a second time.
        return {
            "status": "closed" if position_complete else "partially_closed",
            "order": result["order"],
            "position": new_position,
            "balance": new_balance,
            "fill_quantity": quantity,
            "fill_price": execution_price,
            "gross_pnl": gross_increment,
            "exit_fee": exit_fee_increment,
            "entry_fee_allocated": entry_fee_allocated,
            "remaining_quantity": remaining_quantity,
            "trade": history_item,
        }

    def _estimate_liquidation_equity(self, balance, position, mark_price):
        """按当前剩余仓位估算含不利平仓滑点/手续费的可清算权益。"""
        if not _valid_number(balance):
            raise ValueError("盯市现金余额无效")
        if position is None:
            return float(balance)
        if not _valid_number(mark_price) or mark_price <= 0:
            raise ValueError("盯市价格必须是有限正数")
        if not _valid_number(position.quantity) or position.quantity <= 0:
            raise ValueError("盯市持仓数量无效")
        if position.side == "long":
            exit_price = float(mark_price) * (1 - self.slippage_rate)
            gross_pnl = (exit_price - position.entry_price) * position.quantity
        elif position.side == "short":
            exit_price = float(mark_price) * (1 + self.slippage_rate)
            gross_pnl = (position.entry_price - exit_price) * position.quantity
        else:
            raise ValueError("盯市持仓方向无效")
        exit_fee = exit_price * position.quantity * self.fee_rate
        try:
            equity = math.fsum((float(balance), gross_pnl, -exit_fee))
        except (OverflowError, ValueError):
            raise ValueError("盯市账户权益计算溢出") from None
        if not _valid_number(equity):
            raise ValueError("盯市账户权益计算异常")
        return equity

    @_synchronized
    def open_position(
        self,
        symbol,
        side,
        quantity,
        entry_price,
        stop_loss,
        is_altcoin=False,
        short_approved=False,
        take_profit=None,
        paper_order_id=None,
        paper_order_version=None,
        paper_order_event_id=None,
    ):
        """开设模拟仓位，必须通过风险审核并可选设置止盈。"""

        if self.bankrupt or self.balance <= 0:
            raise ValueError("模拟账户已破产或权益耗尽，禁止新开仓")

        if self.position is not None:
            raise ValueError("当前已有持仓，不能重复开仓")

        if (
            self.cooldown_seconds > 0
            and self.last_stop_loss_timestamp is not None
        ):
            remaining = (
                self.cooldown_seconds
                - (time.time() - self.last_stop_loss_timestamp)
            )

            if remaining > 0:
                raise ValueError(
                    f"止损后观察冷却期尚未结束，剩余{remaining:.0f}秒"
                )

        account_risk = self.account_risk_manager.can_open(
            self.balance
        )
        if not account_risk["allowed"]:
            raise ValueError(account_risk["reason"])

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("交易币种名称无效")

        symbol = symbol.strip().upper()

        if not isinstance(side, str) or side not in ("long", "short"):
            raise ValueError("交易方向无效")

        if side == "short" and not self.allow_short:
            raise ValueError(
                "当前模拟账户默认关闭做空；完整保证金与强平模型完成前不允许启用"
            )

        if not isinstance(is_altcoin, bool):
            raise ValueError("山寨币标记必须是布尔值")

        if not isinstance(short_approved, bool):
            raise ValueError("做空审核状态必须是布尔值")

        values = (quantity, entry_price, stop_loss)

        if not all(_valid_number(value) for value in values):
            raise ValueError("交易参数必须是有效数字")

        quantity = float(quantity)
        entry_price = float(entry_price)
        stop_loss = float(stop_loss)

        if quantity <= 0 or entry_price <= 0 or stop_loss <= 0:
            raise ValueError("交易参数必须大于零")

        # 先检查参考价格下的止损方向，防止滑点掩盖错误方向。
        if side == "long" and stop_loss >= entry_price:
            raise ValueError("多单止损必须低于入场参考价格")

        if side == "short" and stop_loss <= entry_price:
            raise ValueError("空单止损必须高于入场参考价格")

        if take_profit is not None:
            if not _valid_number(take_profit) or take_profit <= 0:
                raise ValueError("止盈价格必须是有限正数")

            take_profit = float(take_profit)

            if side == "long" and take_profit <= entry_price:
                raise ValueError("多单止盈必须高于入场参考价格")

            if side == "short" and take_profit >= entry_price:
                raise ValueError("空单止盈必须低于入场参考价格")

        # 模拟不利的开仓滑点。
        if side == "long":
            execution_price = entry_price * (
                1 + self.slippage_rate
            )
            stop_execution_price = stop_loss * (
                1 - self.slippage_rate
            )
            decision = "LONG"
        else:
            execution_price = entry_price * (
                1 - self.slippage_rate
            )
            stop_execution_price = stop_loss * (
                1 + self.slippage_rate
            )
            decision = "SHORT"

        if not all(
            _valid_number(value) and value > 0
            for value in (execution_price, stop_execution_price)
        ):
            raise ValueError("滑点后的价格无效")

        if take_profit is not None:
            if side == "long" and take_profit <= execution_price:
                raise ValueError("滑点后的多单入场价已接近或超过止盈目标")

            if side == "short" and take_profit >= execution_price:
                raise ValueError("滑点后的空单入场价已接近或低于止盈目标")

        # 仓位名义价值。
        notional = quantity * execution_price

        if not _valid_number(notional) or notional <= 0:
            raise ValueError("仓位名义价值无效")

        # 普通币种最多占账户资金20%；山寨币最多占5%。
        position_limit = self.balance * MAX_POSITION_RATIO

        if is_altcoin:
            position_limit = min(
                position_limit,
                self.balance * MAX_ALTCOIN_POSITION_RATIO,
            )

        if not _valid_number(position_limit):
            raise ValueError("仓位上限计算异常")

        if notional > position_limit:
            raise ValueError("仓位超过账户允许的最大限制")

        # 计算到达止损价时的预估亏损。
        if side == "long":
            gross_risk = (
                execution_price - stop_execution_price
            ) * quantity
        else:
            gross_risk = (
                stop_execution_price - execution_price
            ) * quantity

        # 将开仓和平仓手续费都纳入风险预算。
        entry_fee = notional * self.fee_rate
        estimated_exit_fee = (
            stop_execution_price * quantity * self.fee_rate
        )

        risk_amount = (
            gross_risk + entry_fee + estimated_exit_fee
        )

        if not _valid_number(risk_amount) or risk_amount <= 0:
            raise ValueError("预估交易风险无效")

        if self.account_risk_manager.consecutive_losses > 0:
            guard = evaluate_risk_increase(
                action="new_trade",
                current_notional=0.0,
                proposed_notional=notional,
                current_stop_risk=0.0,
                proposed_stop_risk=risk_amount,
                consecutive_losses=self.account_risk_manager.consecutive_losses,
                max_consecutive_losses=self.account_risk_manager.max_consecutive_losses,
                previous_trade_risk=self.account_risk_manager.last_approved_trade_risk,
                proposed_trade_risk=risk_amount,
            )
            if not guard["allowed"]:
                raise ValueError(
                    "连续亏损后的仓位风险限制拒绝开仓："
                    + ",".join(guard["breaches"])
                )

        # 强制经过最后一道交易安全审核。
        audit = check_trade_permission(
            decision=decision,
            current_position=self.position is not None,
            entry_price=execution_price,
            stop_loss=stop_execution_price,
            risk_amount=risk_amount,
            account_balance=self.balance,
            is_altcoin=is_altcoin,
            short_approved=short_approved,
        )

        if not audit["allowed"]:
            raise ValueError(audit["reason"])

        # 检查手续费扣除后的账户余额。
        if entry_fee >= self.balance:
            raise ValueError("账户余额不足以支付开仓手续费")

        new_balance = self.balance - entry_fee

        if not _valid_number(new_balance) or new_balance < 0:
            raise ValueError("开仓后账户余额异常")

        entry_slippage = abs(
            execution_price - entry_price
        ) * quantity

        if not _valid_number(entry_slippage):
            raise ValueError("开仓滑点计算异常")

        # 所有检查通过后，才正式更新账户状态。
        position = Position(
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=execution_price,
            stop_loss=stop_loss,
            entry_fee=entry_fee,
            entry_reference_price=entry_price,
            entry_slippage=entry_slippage,
            is_altcoin=is_altcoin,
            take_profit=take_profit,
            entry_order_id=paper_order_id,
        )

        previous_risk_state = self.account_risk_manager.snapshot()
        try:
            self.account_risk_manager.last_approved_trade_risk = risk_amount
            self.account_risk_manager.record_equity(
                self._estimate_liquidation_equity(
                    new_balance, position, entry_price,
                ),
                has_open_position=True,
                position_opened_now=True,
            )
            self._persist_state(
                balance=new_balance,
                position=position,
                paper_order_id=paper_order_id,
                paper_order_version=paper_order_version,
                paper_order_event_id=paper_order_event_id,
                paper_order_fill_quantity=quantity if paper_order_id is not None else None,
                paper_order_fill_price=execution_price if paper_order_id is not None else None,
                paper_order_fill_fee=entry_fee if paper_order_id is not None else None,
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            raise

        self.balance = new_balance
        if not (self.state_store is not None and paper_order_id is not None):
            self.position = position

        return self.position

    @_synchronized
    def add_trend_position(
        self,
        quantity,
        market_price,
        new_stop_loss,
        *,
        trend_confirmed,
        structure_confirmed,
        paper_order_id=None,
        paper_order_version=None,
        paper_order_event_id=None,
    ):
        """Add a small, profitable trend pyramid only when structural risk contracts.

        This is deliberately separate from open_position: it cannot average down,
        cannot widen a stop, and cannot increase the pre-add stop-risk budget.
        """
        p = self.position
        if p is None:
            raise ValueError("没有现有持仓，禁止顺势加仓")
        if self.state_store is not None:
            raise ValueError(
                "持久化运行时的ADD订单事件与统一账户结算尚未接入，当前禁止顺势加仓"
            )
        if not isinstance(trend_confirmed, bool) or not isinstance(structure_confirmed, bool):
            raise ValueError("趋势和结构确认标记必须是布尔值")
        if not trend_confirmed or not structure_confirmed:
            raise ValueError("趋势方向或市场结构未重新确认，拒绝加仓")
        if not _valid_number(quantity) or not _valid_number(market_price) or not _valid_number(new_stop_loss):
            raise ValueError("加仓数量、当前价格和结构止损必须是有效数字")
        quantity = float(quantity)
        market_price = float(market_price)
        new_stop_loss = float(new_stop_loss)
        if quantity <= 0 or market_price <= 0 or new_stop_loss <= 0:
            raise ValueError("加仓参数必须大于零")
        if p.close_order_id is not None:
            raise ValueError("现有持仓正在平仓，禁止加仓")
        if quantity > p.quantity * 0.25 + 1e-12:
            raise ValueError("单次顺势加仓不得超过原持仓数量的25%")
        if p.side == "long":
            if market_price <= p.entry_price:
                raise ValueError("多头原持仓未盈利，禁止补仓")
            if not (p.stop_loss <= new_stop_loss < market_price):
                raise ValueError("多头新结构止损必须收紧且低于当前价格")
            execution_price = market_price * (1 + self.slippage_rate)
            stop_execution_price = new_stop_loss * (1 - self.slippage_rate)
        else:
            if market_price >= p.entry_price:
                raise ValueError("空头原持仓未盈利，禁止补仓")
            if not (market_price < new_stop_loss <= p.stop_loss):
                raise ValueError("空头新结构止损必须收紧且高于当前价格")
            execution_price = market_price * (1 - self.slippage_rate)
            stop_execution_price = new_stop_loss * (1 + self.slippage_rate)
        if not all(_valid_number(v) and v > 0 for v in (execution_price, stop_execution_price)):
            raise ValueError("加仓滑点或止损价格无效")

        # Require genuine net unrealized profit after estimated exit costs.
        current_exit = market_price * (1 - self.slippage_rate if p.side == "long" else 1 + self.slippage_rate)
        unrealized = (
            (current_exit - p.entry_price) * p.quantity
            if p.side == "long"
            else (p.entry_price - current_exit) * p.quantity
        )
        estimated_exit_fee = current_exit * p.quantity * self.fee_rate
        if unrealized - estimated_exit_fee - p.entry_fee <= 0:
            raise ValueError("原持仓扣除费用后尚未实现浮盈，禁止顺势加仓")

        new_quantity = p.quantity + quantity
        new_notional = new_quantity * execution_price
        position_limit = self.balance * (
            MAX_ALTCOIN_POSITION_RATIO if p.is_altcoin else MAX_POSITION_RATIO
        )
        if not _valid_number(new_notional) or new_notional > position_limit:
            raise ValueError("加仓后总仓位超过账户允许上限")

        new_entry_fee = quantity * execution_price * self.fee_rate
        new_entry_slippage = abs(execution_price - market_price) * quantity
        combined_entry_price = (
            p.entry_price * p.quantity + execution_price * quantity
        ) / new_quantity
        combined_entry_reference = (
            p.entry_reference_price * p.quantity + market_price * quantity
        ) / new_quantity
        combined_entry_fee = p.entry_fee + new_entry_fee
        combined_entry_slippage = p.entry_slippage + new_entry_slippage

        old_stop_risk = (
            max(0.0, (p.entry_price - p.stop_loss) if p.side == "long" else (p.stop_loss - p.entry_price))
            * p.quantity
            + p.entry_fee
            + p.stop_loss * p.quantity * self.fee_rate
        )
        new_stop_risk = (
            max(0.0, (combined_entry_price - new_stop_loss) if p.side == "long" else (new_stop_loss - combined_entry_price))
            * new_quantity
            + combined_entry_fee
            + stop_execution_price * new_quantity * self.fee_rate
        )
        if not all(_valid_number(v) for v in (old_stop_risk, new_stop_risk)):
            raise ValueError("加仓前后止损风险计算异常")
        guard = evaluate_risk_increase(
            action="add_position",
            current_notional=p.quantity * market_price,
            proposed_notional=new_quantity * execution_price,
            current_stop_risk=old_stop_risk,
            proposed_stop_risk=new_stop_risk,
            current_unrealized_net_pnl=(
                unrealized - estimated_exit_fee - p.entry_fee
            ),
        )
        if not guard["allowed"]:
            if "add_position_increases_stop_risk" in guard["breaches"]:
                raise ValueError("加仓会扩大原持仓止损风险预算，拒绝执行")
            raise ValueError(
                "统一仓位变更风控拒绝加仓：" + ",".join(guard["breaches"])
            )

        if new_entry_fee >= self.balance:
            raise ValueError("账户余额不足以支付加仓手续费")
        new_balance = self.balance - new_entry_fee
        updated = Position(**{
            **asdict(p),
            "quantity": new_quantity,
            "entry_price": combined_entry_price,
            "entry_reference_price": combined_entry_reference,
            "entry_fee": combined_entry_fee,
            "entry_slippage": combined_entry_slippage,
            "stop_loss": new_stop_loss,
        })
        previous_risk_state = self.account_risk_manager.snapshot()
        try:
            self.account_risk_manager.record_equity(
                self._estimate_liquidation_equity(new_balance, updated, market_price),
                has_open_position=True,
            )
            self._persist_state(
                balance=new_balance,
                position=updated,
                paper_order_id=paper_order_id,
                paper_order_version=paper_order_version,
                paper_order_event_id=paper_order_event_id,
                paper_order_fill_quantity=quantity if paper_order_id is not None else None,
                paper_order_fill_price=execution_price if paper_order_id is not None else None,
                paper_order_fill_fee=new_entry_fee if paper_order_id is not None else None,
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            raise
        self.balance = new_balance
        self.position = updated
        return updated

    @_synchronized
    def close_position(
        self,
        exit_price,
        reason="manual",
        paper_order_id=None,
        paper_order_version=None,
        paper_order_event_id=None,
    ):
        """平仓并计算手续费、滑点和盈亏；可原子结算纸面平仓订单。"""

        if self.position is None:
            raise ValueError("当前没有持仓")

        if not _valid_number(exit_price):
            raise ValueError("平仓价格无效")

        exit_price = float(exit_price)

        if exit_price <= 0:
            raise ValueError("平仓价格必须大于零")

        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("平仓原因无效")

        p = self.position

        # 模拟不利的平仓滑点。
        if p.side == "long":
            execution_price = exit_price * (
                1 - self.slippage_rate
            )
        else:
            execution_price = exit_price * (
                1 + self.slippage_rate
            )

        if not _valid_number(execution_price) or execution_price <= 0:
            raise ValueError("滑点后的平仓价格无效")

        if p.side == "long":
            gross_pnl = (
                execution_price - p.entry_price
            ) * p.quantity
        else:
            gross_pnl = (
                p.entry_price - execution_price
            ) * p.quantity

        exit_fee = (
            execution_price * p.quantity * self.fee_rate
        )

        total_fees = p.entry_fee + exit_fee
        net_pnl = gross_pnl - total_fees

        # 开仓手续费已扣除，这里只扣平仓手续费。
        new_balance = self.balance + gross_pnl - exit_fee

        exit_slippage = abs(
            execution_price - exit_price
        ) * p.quantity

        calculated_values = (
            gross_pnl,
            exit_fee,
            total_fees,
            net_pnl,
            new_balance,
            exit_slippage,
        )

        if not all(_valid_number(value) for value in calculated_values):
            raise ValueError("平仓计算结果异常，拒绝更新账户")

        new_bankrupt = new_balance < 0

        result = {
            "position_id": p.position_id,
            "entry_order_id": p.entry_order_id,
            "close_order_id": paper_order_id or p.close_order_id,
            "funding_ledger_version_at_open": p.funding_ledger_version_at_open,
            "cumulative_funding_cashflow_at_open": p.cumulative_funding_cashflow_at_open,
            "symbol": p.symbol,
            "side": p.side,
            "quantity": p.quantity,
            "entry_price": p.entry_price,
            "entry_reference_price": p.entry_reference_price,
            "exit_price": execution_price,
            "exit_reference_price": exit_price,
            "stop_loss": p.stop_loss,
            "take_profit": p.take_profit,
            "gross_pnl": round(gross_pnl, 8),
            "entry_fee": round(p.entry_fee, 8),
            "exit_fee": round(exit_fee, 8),
            "fees": round(total_fees, 8),
            "entry_slippage": round(p.entry_slippage, 8),
            "exit_slippage": round(exit_slippage, 8),
            "net_pnl": round(net_pnl, 8),
            "balance": round(new_balance, 8),
            "bankrupt": new_bankrupt,
            "reason": reason.strip(),
            "is_altcoin": p.is_altcoin,
        }

        previous_risk_state = self.account_risk_manager.snapshot()
        previous_stop_loss_timestamp = self.last_stop_loss_timestamp
        self.account_risk_manager.record_trade(
            net_pnl, has_open_position=True,
        )
        closed_quantity = p.quantity + p.realized_quantity
        closed_entry_fee = p.entry_fee + p.realized_entry_fee
        stop_execution_price = p.stop_loss * (
            1 - self.slippage_rate if p.side == "long"
            else 1 + self.slippage_rate
        )
        closed_trade_risk = (
            abs(p.entry_price - stop_execution_price) * closed_quantity
            + closed_entry_fee
            + stop_execution_price * closed_quantity * self.fee_rate
        )
        if not _valid_number(closed_trade_risk) or closed_trade_risk <= 0:
            self.account_risk_manager.restore(previous_risk_state)
            raise ValueError("已平仓交易的原始止损风险无效")
        self.account_risk_manager.last_approved_trade_risk = closed_trade_risk
        self.account_risk_manager.record_equity(
            new_balance, has_open_position=False,
        )

        if reason.strip() == "stop_loss":
            self.last_stop_loss_timestamp = time.time()

        try:
            self._persist_state(
                balance=new_balance,
                position=None,
                history=[*self.history, result],
                bankrupt=new_bankrupt,
                paper_order_id=paper_order_id,
                paper_order_version=paper_order_version,
                paper_order_event_id=paper_order_event_id,
                paper_order_fill_quantity=(
                    p.quantity if paper_order_id is not None else None
                ),
                paper_order_fill_price=(
                    execution_price if paper_order_id is not None else None
                ),
                paper_order_fill_fee=(
                    exit_fee if paper_order_id is not None else None
                ),
            )
        except (ValueError, RuntimeError):
            self.account_risk_manager.restore(previous_risk_state)
            self.last_stop_loss_timestamp = (
                previous_stop_loss_timestamp
            )
            raise

        self.balance = new_balance
        self.bankrupt = new_bankrupt
        if not (self.state_store is not None and paper_order_id is not None):
            self.history.append(result)
        self.position = None

        return result

    @_synchronized
    def update_price(
        self,
        symbol,
        market_price,
        order_registered_callback=None,
    ):
        """更新行情并监控止损/止盈；可在结算前注册纸面平仓订单。"""

        if self.position is None:
            return None

        if not isinstance(symbol, str):
            raise ValueError("币种名称无效")

        symbol = symbol.strip().upper()

        if symbol != self.position.symbol:
            return None

        if not _valid_number(market_price):
            raise ValueError("实时行情价格无效")

        market_price = float(market_price)

        if market_price <= 0:
            raise ValueError("实时行情价格必须大于零")

        p = self.position
        was_daily_halted = self.account_risk_manager.daily_halted
        self.account_risk_manager.record_equity(
            self._estimate_liquidation_equity(
                self.balance, p, market_price,
            ),
            has_open_position=True,
        )

        close_reason = None
        if p.side == "long":
            if market_price <= p.stop_loss:
                close_reason = "stop_loss"
            elif p.take_profit is not None and market_price >= p.take_profit:
                close_reason = "take_profit"
        elif p.side == "short":
            if market_price >= p.stop_loss:
                close_reason = "stop_loss"
            elif p.take_profit is not None and market_price <= p.take_profit:
                close_reason = "take_profit"

        if close_reason is None:
            if (
                not was_daily_halted
                and self.account_risk_manager.daily_halted
            ):
                # Persist the sticky daily halt once when unrealized loss or
                # incomplete cross-day attribution first trips the breaker.
                self._persist_state(
                    balance=self.balance,
                    position=p,
                    history=self.history,
                    bankrupt=self.bankrupt,
                )
            return None

        order_metadata = {}
        if order_registered_callback is not None:
            order_metadata = order_registered_callback(
                symbol=p.symbol,
                side=p.side,
                quantity=p.quantity,
                exit_price=market_price,
                reason=close_reason,
            )
            if (
                not isinstance(order_metadata, dict)
                or not isinstance(order_metadata.get("order_id"), str)
                or not order_metadata.get("order_id")
                or isinstance(order_metadata.get("version"), bool)
                or not isinstance(order_metadata.get("version"), int)
                or order_metadata["version"] < 0
                or not isinstance(order_metadata.get("fill_event_id"), str)
                or not order_metadata.get("fill_event_id")
            ):
                raise ValueError("平仓订单注册回调返回无效元数据")

        return self.close_position(
            market_price,
            reason=close_reason,
            paper_order_id=order_metadata.get("order_id"),
            paper_order_version=order_metadata.get("version"),
            paper_order_event_id=order_metadata.get("fill_event_id"),
        )
