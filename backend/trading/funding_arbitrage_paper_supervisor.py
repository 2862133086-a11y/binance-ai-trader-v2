"""资金费率套利纸面交易总控运行器。

单一调度入口在无持仓时调用候选入场运行器；已有持仓时只调用
结算与风险生命周期运行器，避免同一账户同时扫描开仓和管理仓位。
"""
from __future__ import annotations

import threading

from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader


class FundingArbitragePaperSupervisor:
    """串行协调纸面入场与持仓生命周期，不提供真实交易路径。"""

    def __init__(
        self,
        paper_trader,
        entry_runtime,
        lifecycle_runtime,
        *,
        poll_interval_seconds=30,
        stop_event=None,
    ):
        if not isinstance(paper_trader, FundingArbitragePaperTrader):
            raise ValueError("只允许FundingArbitragePaperTrader独立模拟账户")
        enforce_paper_only_mode()
        if getattr(entry_runtime, "paper_trader", None) is not paper_trader:
            raise ValueError("入场运行器必须绑定同一个模拟账户")
        if getattr(lifecycle_runtime, "paper_trader", None) is not paper_trader:
            raise ValueError("持仓生命周期运行器必须绑定同一个模拟账户")
        if not callable(getattr(entry_runtime, "run_once", None)):
            raise ValueError("entry_runtime必须提供run_once")
        if not callable(getattr(lifecycle_runtime, "run_once", None)):
            raise ValueError("lifecycle_runtime必须提供run_once")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, int)
            or not 1 <= poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在1到86400秒之间")
        self.paper_trader = paper_trader
        self.entry_runtime = entry_runtime
        self.lifecycle_runtime = lifecycle_runtime
        self.poll_interval_seconds = poll_interval_seconds
        self.stop_event = stop_event or threading.Event()
        self._cycle_lock = threading.Lock()

    def run_once(self):
        if not self._cycle_lock.acquire(blocking=False):
            return self._result(
                "busy",
                "上一轮账户调度尚未结束，本轮拒绝并发执行",
                attempted=False,
            )
        try:
            try:
                account = self.paper_trader.get_state()
            except Exception as error:
                return self._result(
                    "reconciliation_required",
                    f"读取模拟账户失败：{type(error).__name__}",
                    attempted=False,
                )
            if not isinstance(account, dict):
                return self._result(
                    "reconciliation_required",
                    "模拟账户快照格式无效",
                    attempted=False,
                )
            position = account.get("position")
            if position is None:
                route = "entry"
                runtime = self.entry_runtime
            elif isinstance(position, dict):
                route = "position_lifecycle"
                runtime = self.lifecycle_runtime
            else:
                return self._result(
                    "reconciliation_required",
                    "模拟持仓快照格式无效",
                    attempted=False,
                )
            try:
                result = runtime.run_once()
            except Exception as error:
                return self._result(
                    "reconciliation_required",
                    f"{route}运行器异常：{type(error).__name__}",
                    route=route,
                    attempted=False,
                    automatic_retry_allowed=False,
                )
            if not isinstance(result, dict):
                return self._result(
                    "reconciliation_required",
                    f"{route}运行器返回格式无效",
                    route=route,
                    attempted=False,
                )
            return self._result(
                "completed",
                "已按账户状态完成单路径调度",
                route=route,
                result=result,
                attempted=True,
            )
        finally:
            self._cycle_lock.release()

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
        # 总控仅使用各子运行器的run_once；显式停止其后台循环，防止
        # 后续有人单独启动子运行器时意外形成第二个调度入口。
        for runtime in (self.entry_runtime, self.lifecycle_runtime):
            stop = getattr(runtime, "stop", None)
            if callable(stop):
                stop()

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
