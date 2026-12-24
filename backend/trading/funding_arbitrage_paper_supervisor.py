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
        poll_interval_seconds=300,
        position_poll_interval_seconds=10,
        reentry_cooldown_seconds=3600,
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
        if (
            isinstance(position_poll_interval_seconds, bool)
            or not isinstance(position_poll_interval_seconds, int)
            or not 1 <= position_poll_interval_seconds <= 300
        ):
            raise ValueError("position_poll_interval_seconds必须在1到300秒之间")
        if (
            isinstance(reentry_cooldown_seconds, bool)
            or not isinstance(reentry_cooldown_seconds, int)
            or not 0 <= reentry_cooldown_seconds <= 86_400
        ):
            raise ValueError("reentry_cooldown_seconds必须在0到86400秒之间")
        self.clock = clock or (lambda: int(time.time() * 1000))
        if not callable(self.clock):
            raise ValueError("clock必须可调用")
        self.paper_trader = paper_trader
        self.entry_runtime = entry_runtime
        self.lifecycle_runtime = lifecycle_runtime
        self.poll_interval_seconds = poll_interval_seconds
        self.position_poll_interval_seconds = position_poll_interval_seconds
        self.reentry_cooldown_seconds = reentry_cooldown_seconds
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
                self.stop()
                return self._result(
                    "reconciliation_required",
                    f"读取模拟账户失败：{type(error).__name__}",
                    attempted=False,
                )
            if not isinstance(account, dict):
                self.stop()
                return self._result(
                    "reconciliation_required",
                    "模拟账户快照格式无效",
                    attempted=False,
                )
            position = account.get("position")
            if position is None:
                remaining = self._reentry_cooldown_remaining_ms(account)
                if remaining is None:
                    self.stop()
                    return self._result(
                        "reconciliation_required",
                        "最近一次平仓记录或冷却计时无效，禁止自动重新开仓",
                        route="entry",
                        attempted=False,
                        automatic_retry_allowed=False,
                    )
                if remaining > 0:
                    return self._result(
                        "cooldown",
                        "平仓后观察冷却期尚未结束，本轮不扫描或重新开仓",
                        route="entry",
                        attempted=False,
                        cooldown_remaining_ms=remaining,
                    )
                route = "entry"
                runtime = self.entry_runtime
            elif isinstance(position, dict):
                route = "position_lifecycle"
                runtime = self.lifecycle_runtime
            else:
                self.stop()
                return self._result(
                    "reconciliation_required",
                    "模拟持仓快照格式无效",
                    attempted=False,
                )
            try:
                result = runtime.run_once()
            except Exception as error:
                self.stop()
                return self._result(
                    "reconciliation_required",
                    f"{route}运行器异常：{type(error).__name__}",
                    route=route,
                    attempted=False,
                    automatic_retry_allowed=False,
                )
            if not isinstance(result, dict):
                self.stop()
                return self._result(
                    "reconciliation_required",
                    f"{route}运行器返回格式无效",
                    route=route,
                    attempted=False,
                )
            fatal_reason = self._fatal_child_result(result)
            if fatal_reason is not None:
                self.stop()
                return self._result(
                    "reconciliation_required",
                    fatal_reason,
                    route=route,
                    result=result,
                    attempted=True,
                    automatic_retry_allowed=False,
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
            child_result = (
                last_result.get("result")
                if isinstance(last_result, dict)
                and isinstance(last_result.get("result"), dict)
                else {}
            )
            position_opened = child_result.get("status") in {
                "opened", "position_active"
            }
            interval = (
                self.position_poll_interval_seconds
                if isinstance(last_result, dict)
                and (
                    last_result.get("route") == "position_lifecycle"
                    or position_opened
                )
                else self.poll_interval_seconds
            )
            if isinstance(last_result, dict) and last_result.get("status") == "cooldown":
                remaining = last_result.get("cooldown_remaining_ms")
                if isinstance(remaining, int) and not isinstance(remaining, bool) and remaining > 0:
                    interval = min(interval, max(1, (remaining + 999) // 1000))
            self.stop_event.wait(interval)
        return {
            "status": "stopped",
            "mode": "paper_only",
            "live_trading_enabled": False,
            "cycles": cycles,
            "last_result": last_result,
        }


    def _reentry_cooldown_remaining_ms(self, account):
        if self.reentry_cooldown_seconds == 0:
            return 0
        history = getattr(self.paper_trader, "history", None)
        execution_events = getattr(self.paper_trader, "execution_events", None)
        if not isinstance(history, list) or not isinstance(execution_events, list):
            return None
        if not isinstance(account, dict):
            return None
        closed_count = account.get("closed_trades")
        if (
            isinstance(closed_count, bool)
            or not isinstance(closed_count, int)
            or closed_count < 0
            or closed_count != len(history)
        ):
            return None

        recent_events = []
        if history:
            latest_close = history[-1]
            if not isinstance(latest_close, dict):
                return None
            closed_at_ms = latest_close.get("closed_at_ms")
            if (
                isinstance(closed_at_ms, bool)
                or not isinstance(closed_at_ms, int)
                or closed_at_ms <= 0
            ):
                return None
            recent_events.append({
                "timestamp_ms": closed_at_ms,
                "reason": latest_close.get("close_reason", "paper_position_closed"),
            })

        emergency_events = [
            item for item in execution_events
            if isinstance(item, dict)
            and item.get("type") == "unhedged_emergency_unwind"
        ]
        if emergency_events:
            latest_unwind = emergency_events[-1]
            timestamp_ms = latest_unwind.get("timestamp_ms")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return None
            recent_events.append({
                "timestamp_ms": timestamp_ms,
                "reason": latest_unwind.get("reason", "unhedged_emergency_unwind"),
            })
        if not recent_events:
            return 0
        latest = max(recent_events, key=lambda item: item["timestamp_ms"])
        try:
            now_ms = self.clock()
        except Exception:
            return None
        if (
            isinstance(now_ms, bool)
            or not isinstance(now_ms, int)
            or now_ms < latest["timestamp_ms"]
        ):
            return None
        cooldown_until_ms = (
            latest["timestamp_ms"] + self.reentry_cooldown_seconds * 1000
        )
        return max(0, cooldown_until_ms - now_ms)

    @staticmethod
    def _fatal_child_result(result):
        status = result.get("status")
        if status in {
            "error",
            "reconciliation_required",
            "blocked",
            "exit_failed",
            "unknown",
            "partial",
            "emergency_unwind_accounting_failed",
            "emergency_unwind_failed",
            "cancel_other_leg_required",
            "awaiting_counterleg_completion",
            "awaiting_order_updates",
        }:
            return result.get("reason", "子运行器进入停止/人工对账状态")
        settlement = result.get("settlement")
        if isinstance(settlement, dict) and settlement.get("status") in {
            "error", "reconciliation_required"
        }:
            return settlement.get("reason", "资金费结算需要人工对账")
        risk = result.get("risk")
        if isinstance(risk, dict) and risk.get("status") in {
            "error", "reconciliation_required", "exit_failed"
        }:
            return risk.get("warning") or risk.get("reason") or "持仓风险退出结果未知"
        return None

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
