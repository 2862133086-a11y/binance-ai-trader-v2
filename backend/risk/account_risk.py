"""账户级风险保护模块。

控制每日盯市净值回撤。连续亏损次数仅保留为诊断指标，不再作为当日停开仓条件。
模块状态保存在进程内存；PaperTrader启用本地状态存储时会将风险快照与余额、
持仓、订单状态一起原子持久化。
"""

import math
from datetime import datetime, timezone


MAX_CROSS_DAY_MARK_GAP_MS = 5 * 60 * 1000


def _valid_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False

    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


class AccountRiskManager:
    """账户级风险熔断器。

    Paper 模拟不按日内亏损比例或连续亏损笔数暂停开仓。
    仅在跨日权益归属不完整等账务/数据完整性问题时 fail closed。
    """

    def __init__(
        self,
        max_daily_loss_percent=0.02,
        max_consecutive_losses=3,
    ):
        if (
            not _valid_number(max_daily_loss_percent)
            or not 0 < max_daily_loss_percent <= 0.10
        ):
            raise ValueError(
                "每日最大亏损比例必须大于0且不超过10%"
            )

        if (
            isinstance(max_consecutive_losses, bool)
            or not isinstance(max_consecutive_losses, int)
            or max_consecutive_losses < 1
        ):
            raise ValueError("连续亏损次数必须是正整数")

        self.max_daily_loss_percent = float(
            max_daily_loss_percent
        )
        self.max_consecutive_losses = max_consecutive_losses

        self.current_day = None
        self.day_start_balance = None
        self.daily_net_pnl = 0.0
        self.consecutive_losses = 0
        self.last_approved_trade_risk = None
        self.daily_halted = False
        self.halt_reason = None
        self.equity_tracking_enabled = False
        self.last_equity = None
        self.last_equity_timestamp_ms = None
        self.daily_attribution_complete = True

    @staticmethod
    def _utc_now(now=None):
        if now is None:
            return datetime.now(timezone.utc)

        if not isinstance(now, datetime):
            raise ValueError("now 必须是 datetime")

        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now 必须包含时区信息")

        return now.astimezone(timezone.utc)

    def _rollover(self, now, account_balance=None, *, has_open_position=False):
        day = now.date()

        if day != self.current_day:
            self.current_day = day
            if self.equity_tracking_enabled and self.last_equity is not None:
                self.day_start_balance = float(self.last_equity)
                gap_ms = (
                    int(now.timestamp() * 1000) - self.last_equity_timestamp_ms
                    if self.last_equity_timestamp_ms is not None
                    else None
                )
                self.daily_attribution_complete = (
                    not has_open_position
                    or (
                        gap_ms is not None
                        and 0 <= gap_ms <= MAX_CROSS_DAY_MARK_GAP_MS
                    )
                )
            else:
                self.day_start_balance = (
                    float(account_balance)
                    if account_balance is not None
                    else None
                )
                self.daily_attribution_complete = True
            self.daily_net_pnl = 0.0
            self.consecutive_losses = 0
            self.daily_halted = False
            self.halt_reason = None
            if not self.daily_attribution_complete:
                self.daily_halted = True
                self.halt_reason = (
                    "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓"
                )

        elif self.day_start_balance is None and account_balance is not None:
            self.day_start_balance = float(account_balance)

    def _update_halt_state(self):
        if not self.daily_attribution_complete:
            self.daily_halted = True
            self.halt_reason = (
                "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓"
            )
            return
        # Paper trading is a research environment: daily PnL thresholds do not
        # disable entries. Keep attribution-integrity halts above; live trading
        # must introduce its own separately approved account-level loss breaker.


    def snapshot(self):
        """返回可持久化的账户风险状态。"""
        return {
            "current_day": (
                self.current_day.isoformat()
                if self.current_day is not None
                else None
            ),
            "day_start_balance": self.day_start_balance,
            "daily_net_pnl": self.daily_net_pnl,
            "consecutive_losses": self.consecutive_losses,
            "last_approved_trade_risk": self.last_approved_trade_risk,
            "daily_halted": self.daily_halted,
            "halt_reason": self.halt_reason,
            "equity_tracking_enabled": self.equity_tracking_enabled,
            "last_equity": self.last_equity,
            "last_equity_timestamp_ms": self.last_equity_timestamp_ms,
            "daily_attribution_complete": self.daily_attribution_complete,
        }

    def restore(self, state):
        """从持久化数据恢复风险状态；无效状态直接拒绝。"""
        if not isinstance(state, dict):
            raise ValueError("账户风险状态格式无效")

        raw_day = state.get("current_day")
        try:
            current_day = (
                datetime.fromisoformat(raw_day).date()
                if isinstance(raw_day, str)
                else None
            )
        except (TypeError, ValueError):
            raise ValueError("账户风险日期无效") from None

        if raw_day is not None and current_day is None:
            raise ValueError("账户风险日期无效")

        day_start_balance = state.get("day_start_balance")
        if day_start_balance is not None:
            if (
                not _valid_number(day_start_balance)
                or day_start_balance <= 0
            ):
                raise ValueError("当日初始余额无效")
            day_start_balance = float(day_start_balance)

        daily_net_pnl = state.get("daily_net_pnl")
        if not _valid_number(daily_net_pnl):
            raise ValueError("当日累计盈亏无效")
        daily_net_pnl = float(daily_net_pnl)

        consecutive_losses = state.get("consecutive_losses")
        if (
            isinstance(consecutive_losses, bool)
            or not isinstance(consecutive_losses, int)
            or consecutive_losses < 0
        ):
            raise ValueError("连续亏损次数无效")

        last_approved_trade_risk = state.get("last_approved_trade_risk")
        if last_approved_trade_risk is not None:
            if not _valid_number(last_approved_trade_risk) or last_approved_trade_risk <= 0:
                raise ValueError("上笔已批准交易风险无效")
            last_approved_trade_risk = float(last_approved_trade_risk)

        daily_halted = state.get("daily_halted")
        if not isinstance(daily_halted, bool):
            raise ValueError("账户熔断状态无效")

        halt_reason = state.get("halt_reason")
        if halt_reason is not None and not isinstance(halt_reason, str):
            raise ValueError("账户熔断原因无效")

        if daily_halted and not halt_reason:
            raise ValueError("账户熔断原因缺失")

        equity_tracking_enabled = state.get("equity_tracking_enabled", False)
        if not isinstance(equity_tracking_enabled, bool):
            raise ValueError("权益盯市状态无效")
        last_equity = state.get("last_equity")
        if last_equity is not None and not _valid_number(last_equity):
            raise ValueError("最近账户权益无效")
        if last_equity is not None:
            last_equity = float(last_equity)
        last_equity_timestamp_ms = state.get("last_equity_timestamp_ms")
        if last_equity_timestamp_ms is not None and (
            isinstance(last_equity_timestamp_ms, bool)
            or not isinstance(last_equity_timestamp_ms, int)
            or last_equity_timestamp_ms <= 0
        ):
            raise ValueError("最近权益盯市时间无效")
        if "daily_attribution_complete" in state:
            daily_attribution_complete = state["daily_attribution_complete"]
        else:
            # Older snapshots predate the explicit attribution flag. Preserve
            # a legacy data-integrity halt, while clearing only loss-threshold halts.
            legacy_attribution_halt = daily_halted and isinstance(
                halt_reason, str
            ) and (
                "跨日持仓盯市间隔" in halt_reason
                or "日内盈亏归属不完整" in halt_reason
                or "cross-day equity attribution" in halt_reason.lower()
            )
            daily_attribution_complete = not legacy_attribution_halt
        if not isinstance(daily_attribution_complete, bool):
            raise ValueError("日内盈亏归属状态无效")
        if equity_tracking_enabled and (
            last_equity is None or last_equity_timestamp_ms is None
        ):
            raise ValueError("启用权益盯市时必须保存最近权益和时间")
        if not daily_attribution_complete and not daily_halted:
            raise ValueError("日内盈亏归属不完整时必须暂停新开仓")

        self.current_day = current_day
        self.day_start_balance = day_start_balance
        self.daily_net_pnl = daily_net_pnl
        self.consecutive_losses = consecutive_losses
        self.last_approved_trade_risk = last_approved_trade_risk
        # Clear legacy Paper loss-threshold halts when restoring old snapshots.
        # Only incomplete cross-day equity attribution remains an entry blocker.
        self.daily_halted = not daily_attribution_complete
        self.halt_reason = (
            "跨日持仓盯市间隔超过5分钟，日内盈亏归属不完整，暂停新开仓"
            if not daily_attribution_complete
            else None
        )
        self.equity_tracking_enabled = equity_tracking_enabled
        self.last_equity = last_equity
        self.last_equity_timestamp_ms = last_equity_timestamp_ms
        self.daily_attribution_complete = daily_attribution_complete

    def record_equity(
        self, account_equity, now=None, *, has_open_position=False,
        position_opened_now=False,
    ):
        """记录含未实现盈亏和预计平仓成本的账户权益，按UTC日切分净值变化。"""
        if not _valid_number(account_equity):
            raise ValueError("账户权益必须是有限数字")
        if not isinstance(has_open_position, bool) or not isinstance(
            position_opened_now, bool
        ):
            raise ValueError("持仓盯市状态必须是布尔值")
        if position_opened_now and not has_open_position:
            raise ValueError("新开仓标记要求当前存在持仓")
        try:
            equity = float(account_equity)
            current_time = self._utc_now(now)
            timestamp_ms = int(current_time.timestamp() * 1000)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("账户权益盯市参数无效") from None

        if not self.equity_tracking_enabled:
            # 先按旧状态完成日期切换，再启用盯市；避免首次迁移时把旧持仓
            # 的跨日未知区间误判为完整。
            legacy_day = self.current_day
            legacy_day_start = self.day_start_balance
            legacy_daily_pnl = self.daily_net_pnl
            same_legacy_day = (
                legacy_day == current_time.date()
            )
            self._rollover(current_time, equity)
            if same_legacy_day:
                self.day_start_balance = (
                    legacy_day_start
                    if legacy_day_start is not None
                    else equity - legacy_daily_pnl
                )
                self.daily_net_pnl = legacy_daily_pnl
            else:
                self.day_start_balance = equity
                self.daily_net_pnl = 0.0
            self.equity_tracking_enabled = True
            if has_open_position and (
                not position_opened_now
                or not same_legacy_day
                or legacy_day_start is None
            ):
                self.daily_attribution_complete = False
                self.daily_halted = True
                self.halt_reason = (
                    "首次启用权益盯市时已有持仓，缺少跨日基准，暂停新开仓"
                )
        else:
            self._rollover(
                current_time, equity, has_open_position=has_open_position,
            )
        if self.day_start_balance is None:
            self.day_start_balance = equity
        try:
            daily_net_pnl = math.fsum((equity, -self.day_start_balance))
        except (OverflowError, ValueError):
            raise ValueError("账户当日盯市盈亏计算异常") from None
        if not math.isfinite(daily_net_pnl):
            raise ValueError("账户当日盯市盈亏计算结果无效")

        self.daily_net_pnl = daily_net_pnl
        self.last_equity = equity
        self.last_equity_timestamp_ms = timestamp_ms
        self._update_halt_state()
        return {
            "daily_net_pnl": self.daily_net_pnl,
            "daily_attribution_complete": self.daily_attribution_complete,
            "halted": self.daily_halted,
            "reason": self.halt_reason or "账户权益盯市更新",
        }

    def record_cashflow(self, cashflow, funding_timestamp_ms, *, has_open_position):
        """将已结算现金流计入账户权益，不将其伪装成一笔交易盈亏。"""
        if not _valid_number(cashflow):
            raise ValueError("现金流必须是有限数字")
        if not isinstance(has_open_position, bool):
            raise ValueError("持仓状态必须是布尔值")
        if (
            isinstance(funding_timestamp_ms, bool)
            or not isinstance(funding_timestamp_ms, int)
            or funding_timestamp_ms <= 0
        ):
            raise ValueError("资金费结算时间必须是正整数毫秒")
        if (
            not self.equity_tracking_enabled
            or self.last_equity is None
            or self.last_equity_timestamp_ms is None
            or self.current_day is None
        ):
            raise RuntimeError("账户权益基准缺失，资金费现金流要求对账")
        try:
            funding_time = datetime.fromtimestamp(
                funding_timestamp_ms / 1000, tz=timezone.utc
            )
        except (OverflowError, OSError, ValueError):
            raise ValueError("资金费结算时间无效") from None
        if funding_time.date() != self.current_day:
            raise RuntimeError("资金费跨越当前风险日，必须先完成历史风险归属对账")
        if funding_timestamp_ms < self.last_equity_timestamp_ms:
            raise RuntimeError("资金费早于最近权益快照，历史归属不确定，要求对账")

        amount = float(cashflow)
        try:
            updated_equity = math.fsum((self.last_equity, amount))
        except (OverflowError, ValueError):
            raise ValueError("资金费现金流导致账户权益计算异常") from None
        if not math.isfinite(updated_equity):
            raise ValueError("资金费现金流导致账户权益无效")

        previous = self.snapshot()
        try:
            result = self.record_equity(
                updated_equity,
                now=funding_time,
                has_open_position=has_open_position,
            )
        except Exception:
            self.restore(previous)
            raise

        return {
            **result,
            "cashflow": amount,
            "consecutive_losses": self.consecutive_losses,
        }

    def can_open(self, account_balance, now=None, *, has_open_position=False):
        """检查账户是否允许开设新仓位。"""

        if not isinstance(has_open_position, bool):
            return {
                "allowed": False,
                "reason": "账户持仓状态无效，拒绝开仓",
            }
        if not _valid_number(account_balance) or account_balance <= 0:
            return {
                "allowed": False,
                "reason": "账户余额无效，拒绝开仓",
            }

        try:
            balance = float(account_balance)
            current_time = self._utc_now(now)
        except (TypeError, ValueError, OverflowError):
            return {
                "allowed": False,
                "reason": "账户风险检查参数无效",
            }

        if self.equity_tracking_enabled:
            self.record_equity(
                balance, current_time, has_open_position=has_open_position,
            )
        else:
            self._rollover(current_time, balance)
            if has_open_position:
                self.daily_attribution_complete = False
                self.daily_halted = True
                self.halt_reason = (
                    "首次启用权益盯市时已有持仓，缺少跨日基准，暂停新开仓"
                )
            self._update_halt_state()

        if self.daily_halted:
            return {
                "allowed": False,
                "reason": self.halt_reason,
                "daily_net_pnl": self.daily_net_pnl,
                "consecutive_losses": self.consecutive_losses,
            }

        return {
            "allowed": True,
            "reason": "账户级风险检查通过",
            "daily_net_pnl": self.daily_net_pnl,
            "consecutive_losses": self.consecutive_losses,
        }

    def record_trade(self, net_pnl, now=None, *, has_open_position=False):
        """记录已平仓交易的净盈亏并更新熔断状态。"""

        if not isinstance(has_open_position, bool):
            raise ValueError("has_open_position必须是布尔值")
        if not _valid_number(net_pnl):
            raise ValueError("交易净盈亏必须是有限数字")

        try:
            pnl = float(net_pnl)
            current_time = self._utc_now(now)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("交易风险记录参数无效") from None

        self._rollover(current_time, has_open_position=has_open_position)
        if has_open_position and not self.equity_tracking_enabled:
            self.daily_attribution_complete = False
            self.daily_halted = True
            self.halt_reason = (
                "首次启用权益盯市时已有持仓，缺少跨日基准，暂停新开仓"
            )

        if not self.equity_tracking_enabled:
            try:
                daily_net_pnl = math.fsum(
                    (self.daily_net_pnl, pnl)
                )
            except (OverflowError, ValueError):
                raise ValueError("当日累计盈亏计算异常") from None

            if not math.isfinite(daily_net_pnl):
                raise ValueError("当日累计盈亏计算结果无效")

            self.daily_net_pnl = daily_net_pnl

        if pnl < 0:
            self.consecutive_losses += 1
        elif pnl > 0:
            self.consecutive_losses = 0

        self._update_halt_state()

        return {
            "daily_net_pnl": self.daily_net_pnl,
            "consecutive_losses": self.consecutive_losses,
            "halted": self.daily_halted,
            "reason": self.halt_reason or "账户风险状态正常",
        }
