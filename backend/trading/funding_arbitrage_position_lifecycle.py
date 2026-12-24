"""资金费率套利持仓生命周期运行器。

先补记已发生的实际资金费，再读取新鲜公开现货/永续报价并调用
独立风险控制器。只管理已有PaperTrader仓位，不扫描或创建新仓。
"""
from __future__ import annotations

import math
import threading
import time

from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader


class FundingArbitragePositionLifecycleRuntime:
    """纸面持仓的结算、盯市和风险退出调度器。"""

    def __init__(
        self,
        paper_trader,
        settlement_scheduler,
        risk_controller,
        *,
        market_snapshot_fetcher,
        margin_provider,
        clock=None,
        poll_interval_seconds=5,
        stop_event=None,
    ):
        if not isinstance(paper_trader, FundingArbitragePaperTrader):
            raise ValueError("只允许FundingArbitragePaperTrader独立模拟账户")
        enforce_paper_only_mode()
        if getattr(settlement_scheduler, "paper_trader", None) is not paper_trader:
            raise ValueError("结算调度器必须绑定同一个模拟账户")
        if getattr(risk_controller, "paper_trader", None) is not paper_trader:
            raise ValueError("风险控制器必须绑定同一个模拟账户")
        if not callable(getattr(settlement_scheduler, "run_once", None)):
            raise ValueError("settlement_scheduler必须提供run_once")
        if not callable(getattr(risk_controller, "monitor", None)):
            raise ValueError("risk_controller必须提供monitor")
        if not callable(market_snapshot_fetcher) or not callable(margin_provider):
            raise ValueError("市场快照与保证金上下文提供器必须可调用")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, int)
            or not 1 <= poll_interval_seconds <= 300
        ):
            raise ValueError("poll_interval_seconds必须在1到300秒之间")
        self.paper_trader = paper_trader
        self.settlement_scheduler = settlement_scheduler
        self.risk_controller = risk_controller
        self.market_snapshot_fetcher = market_snapshot_fetcher
        self.margin_provider = margin_provider
        self.clock = clock or (lambda: int(time.time() * 1000))
        if not callable(self.clock):
            raise ValueError("clock必须可调用")
        self.poll_interval_seconds = poll_interval_seconds
        self.stop_event = stop_event or threading.Event()

    def run_once(self):
        try:
            account = self.paper_trader.get_state()
        except Exception as error:
            return self._result("error", f"读取模拟账户失败：{type(error).__name__}")
        if not isinstance(account, dict):
            return self._result("reconciliation_required", "模拟账户快照格式无效")
        position = account.get("position")
        if position is None:
            return self._result("no_position", "当前没有需要监控的套利持仓")
        if not isinstance(position, dict):
            return self._result("reconciliation_required", "模拟持仓快照格式无效")
        symbol = position.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            return self._result("reconciliation_required", "模拟持仓缺少有效交易对")

        try:
            settlement = self.settlement_scheduler.run_once()
        except Exception as error:
            settlement = {
                "status": "reconciliation_required",
                "reason": f"结算调度异常：{type(error).__name__}",
                "automatic_retry_allowed": False,
            }
        if not isinstance(settlement, dict):
            settlement = {
                "status": "reconciliation_required",
                "reason": "结算调度返回格式无效",
                "automatic_retry_allowed": False,
            }
        elif settlement.get("status") not in {
            "settled",
            "no_new_events",
            "waiting",
            "data_unavailable",
            "no_position",
            "error",
            "reconciliation_required",
        }:
            settlement = {
                "status": "reconciliation_required",
                "reason": "结算调度返回未知状态",
                "automatic_retry_allowed": False,
                "raw_result": settlement,
            }

        # 结算完成后重新读取账户，避免把旧的会计游标或已关闭持仓用于监控。
        try:
            account = self.paper_trader.get_state()
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"结算后账户状态不可读取：{type(error).__name__}",
                settlement=settlement,
                automatic_retry_allowed=False,
            )
        if not isinstance(account, dict):
            return self._result(
                "reconciliation_required",
                "结算后账户快照格式无效",
                settlement=settlement,
            )
        position = account.get("position")
        if position is None:
            return self._result(
                "position_closed",
                "结算阶段后已无未平仓组合",
                settlement=settlement,
            )
        if not isinstance(position, dict) or position.get("symbol") != symbol.strip().upper():
            return self._result(
                "reconciliation_required",
                "结算后持仓身份发生变化，停止本轮风险评估",
                settlement=settlement,
            )
        if settlement.get("status") == "no_position":
            return self._result(
                "reconciliation_required",
                "结算调度报告无持仓，但账户仍存在持仓",
                settlement=settlement,
                automatic_retry_allowed=False,
            )

        try:
            snapshot = self.market_snapshot_fetcher(symbol.strip().upper())
        except Exception as error:
            return self._result(
                "data_unavailable",
                f"公开市场快照获取失败：{type(error).__name__}",
                settlement=settlement,
            )
        if (
            not isinstance(snapshot, dict)
            or snapshot.get("status") != "success"
            or snapshot.get("symbol") != symbol.strip().upper()
        ):
            return self._result(
                "pause_and_refresh",
                "现货/永续公开行情不可用或交易对不匹配，不使用旧报价退出",
                settlement=settlement,
                market_snapshot=snapshot if isinstance(snapshot, dict) else None,
            )

        try:
            now_ms = self.clock()
        except Exception as error:
            return self._result("error", f"读取监控时钟失败：{type(error).__name__}", settlement=settlement)
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
            return self._result("error", "监控时钟必须返回正整数毫秒", settlement=settlement)

        spot_price = snapshot.get("spot_price")
        perpetual_price = snapshot.get("perpetual_mark_price")
        spot_timestamp = snapshot.get("spot_observed_at_ms")
        perpetual_timestamp = snapshot.get("perpetual_observed_at_ms")
        if (
            not self._positive(spot_price)
            or not self._positive(perpetual_price)
            or not self._timestamp(spot_timestamp)
            or not self._timestamp(perpetual_timestamp)
            or spot_timestamp > now_ms
            or perpetual_timestamp > now_ms
        ):
            return self._result(
                "pause_and_refresh",
                "现货/永续价格或接收时间戳无效，不使用异常报价退出",
                settlement=settlement,
            )

        try:
            margin_context = self.margin_provider(position, account, snapshot)
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"保证金上下文不可用：{type(error).__name__}",
                settlement=settlement,
                automatic_retry_allowed=False,
            )
        required = {"margin_equity_usdt", "maintenance_margin_usdt"}
        if not isinstance(margin_context, dict) or not required.issubset(margin_context):
            return self._result(
                "reconciliation_required",
                "保证金上下文缺少权益或维持保证金数据",
                settlement=settlement,
                automatic_retry_allowed=False,
            )
        allowed = required | {
            "max_basis_deviation_rate",
            "max_leg_notional_mismatch_rate",
            "max_holding_hours",
            "max_data_age_ms",
            "max_loss_usdt",
            "estimated_close_fee_rate",
            "estimated_close_slippage_rate",
            "spot_borrow_available",
            "margin_assumptions",
        }
        if not set(margin_context).issubset(allowed):
            return self._result(
                "reconciliation_required",
                "保证金上下文包含未知字段，拒绝隐式忽略风险参数",
                settlement=settlement,
                automatic_retry_allowed=False,
            )
        if not all(
            self._finite(value)
            for key, value in margin_context.items()
            if key in {"margin_equity_usdt", "maintenance_margin_usdt"}
        ) or margin_context["margin_equity_usdt"] < 0 or margin_context["maintenance_margin_usdt"] <= 0:
            return self._result(
                "reconciliation_required",
                "保证金权益或维持保证金数值无效",
                settlement=settlement,
                automatic_retry_allowed=False,
            )

        try:
            risk = self.risk_controller.monitor(
                spot_price=spot_price,
                perpetual_price=perpetual_price,
                timestamp_ms=now_ms,
                spot_data_timestamp_ms=spot_timestamp,
                perpetual_data_timestamp_ms=perpetual_timestamp,
                **margin_context,
            )
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"持仓风险监控异常：{type(error).__name__}",
                settlement=settlement,
                automatic_retry_allowed=False,
            )
        if not isinstance(risk, dict):
            return self._result(
                "reconciliation_required",
                "风险控制器返回格式无效",
                settlement=settlement,
            )
        try:
            updated_account = self.paper_trader.get_state()
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"风险监控后模拟账户快照不可读取：{type(error).__name__}",
                settlement=settlement,
                risk=risk,
                automatic_retry_allowed=False,
            )
        return self._result(
            "monitored",
            "已完成本轮资金费结算检查与持仓风险监控",
            symbol=symbol.strip().upper(),
            settlement=settlement,
            risk=risk,
            account=updated_account,
        )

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
            self.stop_event.wait(self.poll_interval_seconds)
        return {
            "status": "stopped",
            "mode": "paper_only",
            "live_trading_enabled": False,
            "cycles": cycles,
            "last_result": last_result,
        }

    def stop(self):
        self.stop_event.set()

    @staticmethod
    def _finite(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        try:
            return math.isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            return False

    @classmethod
    def _positive(cls, value):
        return cls._finite(value) and value > 0

    @staticmethod
    def _timestamp(value):
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _result(status, reason, **extra):
        return {
            "status": status,
            "mode": "paper_only",
            "live_trading_enabled": False,
            "automatic_order_submission": False,
            "reason": reason,
            **extra,
        }
