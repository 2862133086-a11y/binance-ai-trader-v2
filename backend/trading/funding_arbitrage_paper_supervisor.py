"""资金费率套利纸面交易总控运行器。

单一调度入口在无持仓时调用候选入场运行器；已有持仓时只调用
结算与风险生命周期运行器，避免同一账户同时扫描开仓和管理仓位。
"""
from __future__ import annotations

import threading
import time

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
        entry_cooldown_seconds=300,
        clock=None,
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
        if (
            isinstance(entry_cooldown_seconds, bool)
            or not isinstance(entry_cooldown_seconds, int)
            or not 1 <= entry_cooldown_seconds <= 86_400
        ):
            raise ValueError("entry_cooldown_seconds必须在1到86400秒之间")
        self.poll_interval_seconds = poll_interval_seconds
        self.entry_cooldown_seconds = entry_cooldown_seconds
        self.clock = clock or (lambda: int(time.time() * 1000))
        if not callable(self.clock):
            raise ValueError("clock必须可调用")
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
                cooldown = self._entry_cooldown_result()
                if cooldown is not None:
                    return cooldown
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
            if result.get("status") in {
                "error",
                "blocked",
                "reconciliation_required",
                "emergency_unwind_failed",
                "emergency_unwind_accounting_failed",
            }:
                self.stop()
            return self._result(
                "completed",
                "已按账户状态完成单路径调度",
                route=route,
                result=result,
                attempted=True,
            )
        finally:
            self._cycle_lock.release()

    def _entry_cooldown_result(self):
        """从持久化平仓历史读取冷却期，重启后仍不会立即重新入场。"""
        history = getattr(self.paper_trader, "history", None)
        if not isinstance(history, list):
            return self._result(
                "reconciliation_required",
                "模拟账户平仓历史不可读取，暂停新开仓",
                route="entry",
                attempted=False,
            )
        if not history:
            return None
        latest = history[-1]
        if not isinstance(latest, dict):
            return self._result(
                "reconciliation_required",
                "最近一笔平仓历史格式无效，暂停新开仓",
                route="entry",
                attempted=False,
            )
        closed_at_ms = latest.get("closed_at_ms")
        if (
            isinstance(closed_at_ms, bool)
            or not isinstance(closed_at_ms, int)
            or closed_at_ms <= 0
        ):
            return self._result(
                "reconciliation_required",
                "最近一笔平仓缺少有效时间戳，暂停新开仓",
                route="entry",
                attempted=False,
            )
        try:
            now_ms = self.clock()
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"读取入场冷却时钟失败：{type(error).__name__}",
                route="entry",
                attempted=False,
            )
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
            return self._result(
                "reconciliation_required",
                "入场冷却时钟必须返回正整数毫秒",
                route="entry",
                attempted=False,
            )
        elapsed_ms = now_ms - closed_at_ms
        remaining_ms = self.entry_cooldown_seconds * 1000 - elapsed_ms
        if remaining_ms > 0:
            return self._result(
                "cooldown",
                "最近一笔模拟平仓后仍处于观察期，暂不重新扫描或开仓",
                route="entry",
                attempted=False,
                remaining_ms=remaining_ms,
                last_close_reason=latest.get("close_reason"),
                last_closed_at_ms=closed_at_ms,
            )
        return None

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
