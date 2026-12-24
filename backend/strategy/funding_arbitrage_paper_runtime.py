"""资金费率套利纸面执行运行器。

把研究运行器的合格候选交给公开订单簿深度模拟器；默认关闭，
只允许FundingArbitragePaperTrader，不提供真实订单或账户接口。
"""
from __future__ import annotations

import os
import threading
from dataclasses import dataclass

from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.funding_arbitrage_execution import (
    FundingArbitrageExecutionCoordinator,
)
from backend.trading.funding_arbitrage_paper_trader import (
    FundingArbitragePaperTrader,
)


@dataclass(frozen=True)
class FundingPaperExecutionConfig:
    enabled: bool = False
    poll_interval_seconds: int = 300
    max_book_age_ms: int = 1500
    max_receive_skew_ms: int = 1500
    max_slippage_bps: float = 25.0
    max_levels: int = 100

    def __post_init__(self):
        if not isinstance(self.enabled, bool):
            raise ValueError("enabled必须是布尔值")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, int)
            or not 30 <= self.poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在30到86400之间")
        for name in ("max_book_age_ms", "max_receive_skew_ms", "max_levels"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name}必须是正整数")
        if self.max_book_age_ms > 10_000 or self.max_receive_skew_ms > 10_000:
            raise ValueError("盘口时效与接收偏差上限不能超过10000毫秒")
        if self.max_levels > 1000:
            raise ValueError("max_levels不能超过1000")
        if (
            isinstance(self.max_slippage_bps, bool)
            or not isinstance(self.max_slippage_bps, (int, float))
            or not 0 < self.max_slippage_bps <= 100
        ):
            raise ValueError("max_slippage_bps必须大于0且不超过100")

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
            )
        except (TypeError, ValueError, OverflowError) as error:
            raise ValueError("资金费率纸面执行环境配置无效") from error


class FundingArbitragePaperRuntime:
    """单仓位、每轮最多一次尝试的资金费率纸面执行编排器。"""

    def __init__(self, config, *, research_runtime, coordinator, stop_event=None):
        if not isinstance(config, FundingPaperExecutionConfig):
            raise ValueError("config必须是FundingPaperExecutionConfig")
        if not callable(getattr(research_runtime, "run_once", None)):
            raise ValueError("research_runtime必须提供run_once")
        if not isinstance(coordinator, FundingArbitrageExecutionCoordinator):
            raise ValueError("coordinator必须是FundingArbitrageExecutionCoordinator")
        if not isinstance(coordinator.paper_trader, FundingArbitragePaperTrader):
            raise ValueError("只允许FundingArbitragePaperTrader纸面账户")
        enforce_paper_only_mode()
        self.config = config
        self.research_runtime = research_runtime
        self.coordinator = coordinator
        self.paper_trader = coordinator.paper_trader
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
        if account.get("bankrupt") is True or account.get("balance", 0) <= 0:
            return {
                "status": "blocked",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "模拟账户已破产或权益耗尽，禁止开新仓",
            }
        if account.get("has_open_position") is True:
            return {
                "status": "position_active",
                "mode": "paper_only",
                "paper_execution_enabled": True,
                "live_trading_enabled": False,
                "attempted": False,
                "reason": "已有未平仓套利组合，本轮不再开仓",
                "account": account,
            }

        try:
            research = self.research_runtime.run_once()
        except Exception as error:
            return self._error(f"研究扫描异常：{type(error).__name__}")
        if (
            not isinstance(research, dict)
            or research.get("mode") != "research_only"
            or research.get("execution_enabled") is not False
            or not isinstance(research.get("reports"), list)
        ):
            return self._error("研究运行器结果不符合只读研究协议")

        candidate_report = next(
            (
                item for item in research["reports"]
                if isinstance(item, dict)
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

        return {
            "status": execution.get("status", "unknown"),
            "mode": "paper_only",
            "paper_execution_enabled": True,
            "live_trading_enabled": False,
            "attempted": True,
            "symbol": candidate["symbol"],
            "execution": execution,
            "account": self.paper_trader.get_state(),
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
