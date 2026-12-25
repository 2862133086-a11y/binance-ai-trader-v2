"""资金费率套利纸面执行运行器。

把研究运行器的合格候选交给公开订单簿深度模拟器；默认关闭，
只允许FundingArbitragePaperTrader，不提供真实订单或账户接口。
"""
from __future__ import annotations

import math
import os
import signal
import threading
from dataclasses import dataclass

from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.funding_arbitrage_execution import (
    FundingArbitrageExecutionCoordinator,
)
from backend.trading.funding_arbitrage_paper_trader import (
    FundingArbitragePaperTrader,
)


def _valid_finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _validate_research_notional(
    notional, *, initial_balance, max_notional_percent, max_slippage_bps
):
    if (
        not _valid_finite_number(notional)
        or not _valid_finite_number(initial_balance)
        or not _valid_finite_number(max_notional_percent)
        or not 0 < max_notional_percent <= 0.25
        or not _valid_finite_number(max_slippage_bps)
        or not 0 <= max_slippage_bps <= 100
        or not 0 < notional <= (
            initial_balance * max_notional_percent
            / (1 + max_slippage_bps / 10_000)
        )
    ):
        raise ValueError(
            "研究名义金额必须大于零且不超过模拟账户单腿仓位上限"
        )
    return float(notional)


@dataclass(frozen=True)
class FundingPaperExecutionConfig:
    enabled: bool = False
    poll_interval_seconds: int = 300
    max_book_age_ms: int = 1500
    max_receive_skew_ms: int = 1500
    max_slippage_bps: float = 25.0
    max_levels: int = 100
    max_notional_percent: float = 0.10
    max_settlement_events_per_cycle: int = 50
    position_poll_interval_seconds: int = 10
    reentry_cooldown_seconds: int = 3600
    max_loss_usdt: float = 1.0

    def __post_init__(self):
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled必须是布尔值")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, int)
            or not 30 <= self.poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在30到86400之间")
        for name in ("max_book_age_ms", "max_levels"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name}必须是正整数")
        if not 100 <= self.max_book_age_ms <= 10_000:
            raise ValueError("盘口时效max_book_age_ms必须在100到10000毫秒之间")
        if (
            isinstance(self.max_receive_skew_ms, bool)
            or not isinstance(self.max_receive_skew_ms, int)
            or not 0 <= self.max_receive_skew_ms <= 10_000
        ):
            raise ValueError("max_receive_skew_ms必须在0到10000毫秒之间")
        if self.max_levels > 1000:
            raise ValueError("max_levels不能超过1000")
        if (
            isinstance(self.max_settlement_events_per_cycle, bool)
            or not isinstance(self.max_settlement_events_per_cycle, int)
            or not 1 <= self.max_settlement_events_per_cycle <= 50
        ):
            raise ValueError("max_settlement_events_per_cycle必须在1到50之间")
        if (
            isinstance(self.position_poll_interval_seconds, bool)
            or not isinstance(self.position_poll_interval_seconds, int)
            or not 1 <= self.position_poll_interval_seconds <= 300
        ):
            raise ValueError("position_poll_interval_seconds必须在1到300秒之间")
        if (
            isinstance(self.reentry_cooldown_seconds, bool)
            or not isinstance(self.reentry_cooldown_seconds, int)
            or not 0 <= self.reentry_cooldown_seconds <= 86_400
        ):
            raise ValueError("reentry_cooldown_seconds必须在0到86400秒之间")
        if (
            not _valid_finite_number(self.max_loss_usdt)
            or not 0 < self.max_loss_usdt <= 200
        ):
            raise ValueError("max_loss_usdt必须大于0且不超过200 USDT")
        if (
            isinstance(self.max_slippage_bps, bool)
            or not _valid_finite_number(self.max_slippage_bps)
            or not 0 < self.max_slippage_bps <= 100
        ):
            raise ValueError("max_slippage_bps必须大于0且不超过100")
        if (
            not _valid_finite_number(self.max_notional_percent)
            or not 0 < self.max_notional_percent <= 0.25
        ):
            raise ValueError("max_notional_percent必须大于0且不超过25%")

    @classmethod
    def from_env(cls, environ=None):
        values = os.environ if environ is None else environ
        enabled = values.get("FUNDING_PAPER_EXECUTION_ENABLED", "").strip().lower()
        if enabled not in {"1", "true", "yes", "on"}:
            raise RuntimeError(
                "资金费率纸面执行默认关闭，必须显式设置"
                "FUNDING_PAPER_EXECUTION_ENABLED=true"
            )
        try:
            return cls(
                enabled=True,
                poll_interval_seconds=int(values.get("FUNDING_PAPER_EXECUTION_POLL_SECONDS", "300")),
                max_book_age_ms=int(values.get("FUNDING_PAPER_EXECUTION_MAX_BOOK_AGE_MS", "1500")),
                max_receive_skew_ms=int(values.get("FUNDING_PAPER_EXECUTION_MAX_RECEIVE_SKEW_MS", "1500")),
                max_slippage_bps=float(values.get("FUNDING_PAPER_EXECUTION_MAX_SLIPPAGE_BPS", "25")),
                max_levels=int(values.get("FUNDING_PAPER_EXECUTION_MAX_LEVELS", "100")),
                max_notional_percent=float(
                    values.get("FUNDING_PAPER_MAX_NOTIONAL_PERCENT", "0.10")
                ),
                max_settlement_events_per_cycle=int(
                    values.get("FUNDING_PAPER_SETTLEMENT_MAX_EVENTS_PER_CYCLE", "50")
                ),
                position_poll_interval_seconds=int(
                    values.get("FUNDING_PAPER_POSITION_POLL_SECONDS", "10")
                ),
                reentry_cooldown_seconds=int(
                    values.get("FUNDING_PAPER_REENTRY_COOLDOWN_SECONDS", "3600")
                ),
                max_loss_usdt=float(values.get("FUNDING_PAPER_MAX_LOSS_USDT", "1.0")),
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("资金费率纸面执行环境配置无效") from error



class UnifiedLedgerExecutionNotIntegrated(RuntimeError):
    """Raised while the legacy isolated-account arbitrage runtime is disabled."""


def require_unified_arbitrage_execution():
    """Prevent production startup from creating a second spendable paper account."""
    raise UnifiedLedgerExecutionNotIntegrated(
        "资金费率套利仍使用独立模拟账户；统一账本尚未接管双腿成交、"
        "持仓、费用、资金费结算和紧急退出。为防止创建第二个200 USDT账户，"
        "生产套利运行器保持关闭；请继续使用只读研究运行器。"
    )


class FundingArbitragePaperRuntime:
    """单仓位、每轮最多一次尝试的资金费率纸面执行编排器。"""

    def __init__(
        self,
        config,
        *,
        research_runtime,
        coordinator,
        settlement_scheduler=None,
        stop_event=None,
    ):
        if not isinstance(config, FundingPaperExecutionConfig):
            raise ValueError("config必须是FundingPaperExecutionConfig")
        if not callable(getattr(research_runtime, "run_once", None)):
            raise ValueError("research_runtime必须提供run_once")
        if not isinstance(coordinator, FundingArbitrageExecutionCoordinator):
            raise ValueError("coordinator必须是FundingArbitrageExecutionCoordinator")
        if not isinstance(coordinator.paper_trader, FundingArbitragePaperTrader):
            raise ValueError("只允许FundingArbitragePaperTrader纸面账户")
        trader_notional_limit = getattr(
            coordinator.paper_trader, "max_notional_percent", None
        )
        if (
            not _valid_finite_number(trader_notional_limit)
            or trader_notional_limit > config.max_notional_percent
        ):
            raise ValueError("模拟账户单腿仓位上限不得高于运行器风险上限")
        enforce_paper_only_mode()
        self.config = config
        self.research_runtime = research_runtime
        self.coordinator = coordinator
        if settlement_scheduler is not None:
            if not callable(getattr(settlement_scheduler, "run_once", None)):
                raise ValueError("settlement_scheduler必须提供run_once")
            if getattr(settlement_scheduler, "paper_trader", None) is not coordinator.paper_trader:
                raise ValueError("结算调度器必须绑定同一个资金费率模拟账户")
        self.paper_trader = coordinator.paper_trader
        self.settlement_scheduler = settlement_scheduler
        self._settlement_halted = False
        self.stop_event = stop_event or threading.Event()

    def run_once(self):
        if not self.config.enabled:
            return {
                "status": "disabled",
                "mode": "paper_only",
                "paper_execution_enabled": False,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "纸面执行默认关闭",
            }

        try:
            account = self.paper_trader.get_state()
        except Exception as error:
            return self._error(f"读取模拟账户失败：{type(error).__name__}")
        if not isinstance(account, dict):
            return self._error("模拟账户状态格式无效")
        balance = account.get("balance")
        bankrupt = account.get("bankrupt")
        has_open_position = account.get("has_open_position")
        if (
            not _valid_finite_number(balance)
            or not isinstance(bankrupt, bool)
            or not isinstance(has_open_position, bool)
        ):
            return self._error("模拟账户状态缺少有效余额、破产或持仓标记")
        if bankrupt or balance <= 0:
            if has_open_position:
                self._settlement_halted = True
                self.stop_event.set()
                return {
                    "status": "reconciliation_required",
                    "mode": "paper_only",
                    "paper_execution_enabled": True,
                    "live_trading_enabled": False,
                    "attempted": False,
                    "reason": "模拟账户权益耗尽但仍有套利持仓，停止运行并要求人工处置",
                    "automatic_retry_allowed": False,
                    "account": account,
                }
            self.stop_event.set()
            return {
                "status": "blocked",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "模拟账户已破产或权益耗尽，停止运行并禁止开新仓",
            }
        if self._settlement_halted:
            return {
                "status": "reconciliation_required",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "资金费结算已进入人工对账状态，禁止自动重试和新开仓",
                "automatic_retry_allowed": False,
                "account": account,
            }

        if has_open_position is True:
            settlement = None
            if self.settlement_scheduler is not None:
                try:
                    settlement = self.settlement_scheduler.run_once()
                except Exception as error:
                    settlement = {
                        "status": "reconciliation_required",
                        "reason": f"资金费结算调度异常：{type(error).__name__}",
                    }
                if not isinstance(settlement, dict):
                    settlement = {
                        "status": "reconciliation_required",
                        "reason": "资金费结算调度返回格式无效",
                    }
                settlement_status = settlement.get("status")
                if settlement_status in {"error", "reconciliation_required"}:
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": settlement.get("reason", "资金费结算需要人工对账"),
                        "settlement": settlement,
                        "automatic_retry_allowed": False,
                        "account": account,
                    }
                if settlement_status == "data_unavailable":
                    return {
                        "status": "data_unavailable",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": settlement.get("reason", "公开结算数据暂不可用"),
                        "settlement": settlement,
                        "account": account,
                    }
                if settlement_status == "no_position" or settlement_status not in {
                    "settled", "no_new_events", "waiting"
                }:
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": "资金费结算状态与模拟持仓不一致",
                        "settlement": settlement,
                        "automatic_retry_allowed": False,
                        "account": account,
                    }
                try:
                    account = self.paper_trader.get_state()
                except Exception as error:
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": f"资金费结算后账户快照不可读取：{type(error).__name__}",
                        "settlement": settlement,
                        "automatic_retry_allowed": False,
                    }
                if not isinstance(account, dict):
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": "资金费结算后账户快照格式无效",
                        "settlement": settlement,
                        "automatic_retry_allowed": False,
                    }
                updated_balance = account.get("balance")
                updated_bankrupt = account.get("bankrupt")
                updated_has_position = account.get("has_open_position")
                if (
                    not _valid_finite_number(updated_balance)
                    or not isinstance(updated_bankrupt, bool)
                    or updated_has_position is not True
                ):
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": "资金费结算后账户状态与未平仓持仓不一致",
                        "settlement": settlement,
                        "automatic_retry_allowed": False,
                    }
                if updated_bankrupt or updated_balance <= 0:
                    self._settlement_halted = True
                    self.stop_event.set()
                    return {
                        "status": "reconciliation_required",
                        "mode": "paper_only",
                        "paper_execution_enabled": True,
                        "live_trading_enabled": False,
                        "attempted": False,
                        "reason": "资金费结算后模拟账户权益耗尽且持仓仍存在，停止运行并要求人工处置",
                        "settlement": settlement,
                        "account": account,
                        "automatic_retry_allowed": False,
                    }
            return {
                "status": "position_active",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "已有未平仓套利组合，本轮不再开仓",
                "settlement_monitoring_enabled": self.settlement_scheduler is not None,
                "settlement": settlement,
                "account": account,
            }

        try:
            research = self.research_runtime.run_once()
        except Exception as error:
            return self._error(f"研究扫描异常：{type(error).__name__}")
        if (
            not isinstance(research, dict)
            or research.get("status") != "success"
            or research.get("mode") != "research_only"
            or research.get("execution_enabled") is not False
            or not isinstance(research.get("reports"), list)
        ):
            return self._error("研究运行器结果不符合只读研究协议")

        candidate_report = next(
            (
                item for item in research["reports"]
                if isinstance(item, dict)
                and item.get("status") == "success"
                and item.get("execution_enabled") is False
                and item.get("decision") == "SIMULATED_CANDIDATE"
                and isinstance(item.get("candidate"), dict)
            ),
            None,
        )
        if candidate_report is None:
            return {
                "status": "no_candidate",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "research": research,
            }

        candidate = candidate_report["candidate"]
        if (
            candidate.get("status") != "eligible"
            or candidate.get("decision") != "SIMULATED_CANDIDATE"
            or candidate.get("symbol") != candidate_report.get("symbol")
        ):
            return self._error("研究候选与报告交易对或准入状态不一致")
        spot_notional = candidate.get("spot_notional_usdt")
        perpetual_notional = candidate.get("perpetual_notional_usdt")
        if (
            not _valid_finite_number(spot_notional)
            or not _valid_finite_number(perpetual_notional)
            or spot_notional <= 0
            or perpetual_notional <= 0
        ):
            return self._error("候选双腿名义金额无效", attempted=False)
        dynamic_leg_cap = (
            balance
            * self.config.max_notional_percent
            / (1 + self.config.max_slippage_bps / 10_000)
        )
        if max(spot_notional, perpetual_notional) > dynamic_leg_cap:
            return {
                "status": "no_candidate",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "候选名义金额超过当前模拟账户扣除滑点缓冲后的单腿仓位上限",
                "max_leg_notional_usdt": round(dynamic_leg_cap, 8),
            }

        try:
            execution = self.coordinator.execute_from_public_order_books(
                candidate,
                max_book_age_ms=self.config.max_book_age_ms,
                max_receive_skew_ms=self.config.max_receive_skew_ms,
                max_slippage_bps=self.config.max_slippage_bps,
                max_levels=self.config.max_levels,
            )
        except Exception as error:
            # 不自动重试：若异常发生在账户记账之后，重试可能重复处理未知结果。
            return {
                "status": "reconciliation_required",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": True,
                "symbol": candidate["symbol"],
                "reason": f"纸面执行结果未知：{type(error).__name__}",
                "automatic_retry_allowed": False,
            }

        if not isinstance(execution, dict):
            return {
                "status": "reconciliation_required",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": True,
                "symbol": candidate["symbol"],
                "reason": "模拟执行器返回格式无效，禁止自动重试",
                "automatic_retry_allowed": False,
            }
        try:
            updated_account = self.paper_trader.get_state()
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": True,
                "symbol": candidate["symbol"],
                "execution": execution,
                "reason": f"执行后模拟账户快照不可读取：{type(error).__name__}",
                "automatic_retry_allowed": False,
            }
        return {
            "status": execution.get("status", "unknown"),
            "mode": "paper_only",
            "paper_execution_enabled": True,
            "live_trading_enabled": False,
            "attempted": True,
            "symbol": candidate["symbol"],
            "execution": execution,
            "account": updated_account,
        }

    @staticmethod
    def _error(reason):
        return {
            "status": "error",
            "mode": "paper_only",
            "paper_execution_enabled": True,
            "live_trading_enabled": False,
            "attempted": False,
            "reason": reason,
        }

    def run_forever(self, *, max_cycles=None):
        if max_cycles is not None and (
            isinstance(max_cycles, bool)
            or not isinstance(max_cycles, int)
            or max_cycles <= 0
        ):
            raise ValueError("max_cycles必须是正整数或None")
        cycles = 0
        last_result = None
        while not self.stop_event.is_set():
            last_result = self.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self.stop_event.wait(self.config.poll_interval_seconds)
        return {
            "status": "stopped",
            "mode": "paper_only",
            "paper_execution_enabled": self.config.enabled,
            "live_trading_enabled": False,
            "cycles": cycles,
            "last_result": last_result,
        }

    def stop(self):
        self.stop_event.set()

def load_funding_paper_margin_assumptions(environ=None):
    """读取部署者明确提供的纸面保证金率；不猜测交易所分档规则。"""
    values = os.environ if environ is None else environ
    required = {
        "spot_collateral_rate": "FUNDING_PAPER_SPOT_COLLATERAL_RATE",
        "perpetual_initial_margin_rate": "FUNDING_PAPER_PERPETUAL_INITIAL_MARGIN_RATE",
        "perpetual_maintenance_margin_rate": "FUNDING_PAPER_PERPETUAL_MAINTENANCE_MARGIN_RATE",
    }
    missing = [name for name in required.values() if not str(values.get(name, "")).strip()]
    if missing:
        raise RuntimeError(
            "启用持仓风险监控前必须明确配置保证金假设：" + ", ".join(missing)
        )
    try:
        assumptions = {
            key: float(values[name]) for key, name in required.items()
        }
        assumptions["additional_buffer_rate"] = float(
            values.get("FUNDING_PAPER_ADDITIONAL_BUFFER_RATE", "0.10")
        )
        assumptions["minimum_maintenance_coverage"] = float(
            values.get("FUNDING_PAPER_MIN_MAINTENANCE_COVERAGE", "1.5")
        )
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError("资金费率纸面保证金假设必须为有限数字") from error

    from backend.risk.funding_arbitrage_margin import estimate_funding_arbitrage_margin

    validation = estimate_funding_arbitrage_margin(
        {
            "spot_side": "long",
            "perpetual_side": "short",
            "spot_quantity": 0.001,
            "perpetual_quantity": 0.001,
        },
        spot_price=100.0,
        perpetual_price=100.0,
        account_equity_usdt=200.0,
        **assumptions,
    )
    if validation.get("status") != "success":
        raise ValueError(
            "纸面保证金假设无效：" + str(validation.get("reason", "参数验证失败"))
        )
    return assumptions


def build_funding_paper_margin_provider(margin_assumptions, *, max_loss_usdt):
    """用模拟账本现金余额加双腿未实现价格损益计算标记权益。"""
    if not isinstance(margin_assumptions, dict):
        raise ValueError("margin_assumptions必须是显式保证金参数字典")
    if not _valid_finite_number(max_loss_usdt) or max_loss_usdt <= 0:
        raise ValueError("max_loss_usdt必须为有限正数")

    from backend.risk.funding_arbitrage_margin import estimate_funding_arbitrage_margin

    assumptions = dict(margin_assumptions)
    required_assumptions = {
        "spot_collateral_rate",
        "perpetual_initial_margin_rate",
        "perpetual_maintenance_margin_rate",
        "additional_buffer_rate",
        "minimum_maintenance_coverage",
    }
    if not required_assumptions.issubset(assumptions):
        raise ValueError("margin_assumptions缺少必需的保证金率字段")
    validation = estimate_funding_arbitrage_margin(
        {
            "spot_side": "long",
            "perpetual_side": "short",
            "spot_quantity": 0.001,
            "perpetual_quantity": 0.001,
        },
        spot_price=100.0,
        perpetual_price=100.0,
        account_equity_usdt=200.0,
        **assumptions,
    )
    if validation.get("status") != "success":
        raise ValueError("margin_assumptions无效：" + str(validation.get("reason")))

    def provide(position, account, snapshot):
        if not isinstance(position, dict) or not isinstance(account, dict):
            raise ValueError("持仓或模拟账户快照格式无效")
        balance = account.get("balance")
        spot_price = snapshot.get("spot_price")
        perpetual_price = snapshot.get("perpetual_mark_price")
        if not all(
            _valid_finite_number(value)
            for value in (balance, spot_price, perpetual_price)
        ):
            raise ValueError("模拟现金余额或标记价格无效")
        if spot_price <= 0 or perpetual_price <= 0:
            raise ValueError("标记价格必须为正数")
        spot_quantity = position.get("spot_quantity")
        perpetual_quantity = position.get("perpetual_quantity")
        spot_entry = position.get("spot_entry_price")
        perpetual_entry = position.get("perpetual_entry_price")
        if not all(
            _valid_finite_number(value) and value > 0
            for value in (spot_quantity, perpetual_quantity, spot_entry, perpetual_entry)
        ):
            raise ValueError("持仓数量或入场价格无效")
        if position.get("spot_side") not in {"long", "short"} or position.get(
            "perpetual_side"
        ) not in {"long", "short"}:
            raise ValueError("持仓双腿方向无效")
        if position["spot_side"] == position["perpetual_side"]:
            raise ValueError("套利双腿方向必须相反")
        spot_sign = 1 if position["spot_side"] == "long" else -1
        perpetual_sign = 1 if position["perpetual_side"] == "long" else -1
        spot_pnl = (spot_price - spot_entry) * spot_quantity * spot_sign
        perpetual_pnl = (
            (perpetual_price - perpetual_entry)
            * perpetual_quantity
            * perpetual_sign
        )
        marked_equity = float(balance) + spot_pnl + perpetual_pnl
        maintenance_floor = (
            perpetual_quantity
            * perpetual_price
            * assumptions["perpetual_maintenance_margin_rate"]
        )
        if not math.isfinite(marked_equity) or not _valid_finite_number(maintenance_floor) or maintenance_floor <= 0:
            raise ValueError("标记权益或维持保证金估算无效")

        context = {
            "margin_equity_usdt": marked_equity,
            "maintenance_margin_usdt": maintenance_floor,
            "max_loss_usdt": float(max_loss_usdt),
            "max_basis_deviation_rate": 0.01,
            "max_leg_notional_mismatch_rate": 0.02,
            "max_holding_hours": 72,
            "max_data_age_ms": 30_000,
            "estimated_close_fee_rate": 0.001,
            "estimated_close_slippage_rate": 0.0005,
            "spot_borrow_available": False,
        }
        # 权益<=0时不能调用要求正权益的保证金估算器；保留负权益交给风险控制器，
        # 让覆盖倍数和最大亏损规则触发退出，而不是误判为普通数据缺失。
        if (
            marked_equity > 0
            and position["spot_side"] == "short"
            and context["spot_borrow_available"] is False
        ):
            # 旧账本若恢复出无法继续借币的现货空头，交给风险控制器立即退出；
            # 不让保证金估算器先以“借币不可用”拒绝上下文而跳过退出路径。
            return context
        if marked_equity > 0:
            estimate = estimate_funding_arbitrage_margin(
                position,
                spot_price=spot_price,
                perpetual_price=perpetual_price,
                account_equity_usdt=marked_equity,
                **assumptions,
            )
            if estimate.get("status") != "success":
                raise ValueError(
                    "动态保证金估算失败：" + str(estimate.get("reason", "未知错误"))
                )
            context["maintenance_margin_usdt"] = estimate[
                "maintenance_margin_estimate_usdt"
            ]
            context["margin_assumptions"] = assumptions
        return context

    return provide





def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    """启动统一纸面总控：空仓研究入场，有仓位先结算再监控风险。"""
    del argv
    import json

    history_store = None
    account_store = None
    previous_handlers = {}
    try:
        from backend.market_data.funding_arbitrage_history_store import (
            FundingArbitrageHistoryStore,
        )
        from backend.market_data.funding_arbitrage_market_data import (
            get_funding_arbitrage_risk_market_snapshot,
        )
        from backend.strategy.funding_research_runtime import (
            FundingResearchConfig,
            FundingResearchRuntime,
        )
        from backend.trading.funding_arbitrage_account_store import (
            FundingArbitrageAccountStore,
        )
        from backend.trading.funding_arbitrage_paper_settlement import (
            FundingArbitragePaperSettlementScheduler,
        )
        from backend.trading.funding_arbitrage_paper_supervisor import (
            FundingArbitragePaperSupervisor,
        )
        from backend.trading.funding_arbitrage_position_lifecycle import (
            FundingArbitragePositionLifecycleRuntime,
        )
        from backend.trading.funding_arbitrage_risk_controller import (
            FundingArbitrageRiskController,
        )

        config = FundingPaperExecutionConfig.from_env()
        if config.enabled:
            require_unified_arbitrage_execution()
        margin_assumptions = load_funding_paper_margin_assumptions()
        margin_provider = build_funding_paper_margin_provider(
            margin_assumptions,
            max_loss_usdt=config.max_loss_usdt,
        )
        research_config = FundingResearchConfig.from_env()
        _validate_research_notional(
            research_config.notional_usdt,
            initial_balance=200.0,
            max_notional_percent=config.max_notional_percent,
            max_slippage_bps=config.max_slippage_bps,
        )
        history_store = FundingArbitrageHistoryStore(
            research_config.database_path
        )
        account_store = FundingArbitrageAccountStore(
            os.getenv(
                "FUNDING_PAPER_DB_PATH",
                "data/funding_arbitrage_paper.sqlite3",
            )
        )
        account_key = os.getenv(
            "FUNDING_PAPER_ACCOUNT_KEY",
            "funding-arbitrage-paper",
        ).strip()
        paper_trader = FundingArbitragePaperTrader(
            initial_balance=200.0,
            max_notional_percent=config.max_notional_percent,
            max_leg_mismatch_percent=0.01,
            spot_borrow_available=False,
            state_store=account_store,
            account_key=account_key,
        )
        research_runtime = FundingResearchRuntime(
            research_config,
            history_store=history_store,
        )
        coordinator = FundingArbitrageExecutionCoordinator(paper_trader)
        settlement_scheduler = FundingArbitragePaperSettlementScheduler(
            paper_trader,
            history_store,
            max_events_per_cycle=config.max_settlement_events_per_cycle,
        )
        entry_runtime = FundingArbitragePaperRuntime(
            config,
            research_runtime=research_runtime,
            coordinator=coordinator,
            settlement_scheduler=settlement_scheduler,
        )
        lifecycle_runtime = FundingArbitragePositionLifecycleRuntime(
            paper_trader,
            settlement_scheduler,
            FundingArbitrageRiskController(paper_trader),
            market_snapshot_fetcher=get_funding_arbitrage_risk_market_snapshot,
            margin_provider=margin_provider,
            poll_interval_seconds=config.position_poll_interval_seconds,
        )
        supervisor = FundingArbitragePaperSupervisor(
            paper_trader,
            entry_runtime,
            lifecycle_runtime,
            poll_interval_seconds=config.poll_interval_seconds,
            position_poll_interval_seconds=config.position_poll_interval_seconds,
            reentry_cooldown_seconds=config.reentry_cooldown_seconds,
        )

        def request_stop(_signum, _frame):
            supervisor.stop()

        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_stop)
        result = supervisor.run_forever()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        last_cycle = result.get("last_result") if isinstance(result, dict) else None
        child_result = (
            last_cycle.get("result")
            if isinstance(last_cycle, dict)
            and isinstance(last_cycle.get("result"), dict)
            else None
        )
        fatal_statuses = {
            "error",
            "blocked",
            "reconciliation_required",
            "emergency_unwind_failed",
            "emergency_unwind_accounting_failed",
        }
        settlement_result = (
            child_result.get("settlement")
            if isinstance(child_result, dict)
            and isinstance(child_result.get("settlement"), dict)
            else None
        )
        risk_result = (
            child_result.get("risk")
            if isinstance(child_result, dict)
            and isinstance(child_result.get("risk"), dict)
            else None
        )
        if (
            isinstance(last_cycle, dict)
            and last_cycle.get("status") in fatal_statuses
        ) or (
            isinstance(child_result, dict)
            and child_result.get("status") in fatal_statuses
        ) or (
            isinstance(settlement_result, dict)
            and settlement_result.get("status") in {"error", "reconciliation_required"}
        ) or (
            isinstance(risk_result, dict)
            and risk_result.get("status") in {"error", "reconciliation_required", "exit_failed"}
        ):
            return 1
        return 0 if result.get("status") == "stopped" else 1
    except UnifiedLedgerExecutionNotIntegrated as error:
        print(json.dumps({
            "status": "blocked",
            "mode": "paper_only",
            "paper_execution_enabled": False,
            "live_trading_enabled": False,
            "reason": str(error),
        }, ensure_ascii=False))
        return 2
    except Exception as error:
        print(json.dumps({
            "status": "error",
            "mode": "paper_only",
            "live_trading_enabled": False,
            "reason": f"{type(error).__name__}: {error}",
        }, ensure_ascii=False))
        return 2
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
        if account_store is not None:
            account_store.close()
        if history_store is not None:
            history_store.close()


if __name__ == "__main__":
    raise SystemExit(main())
