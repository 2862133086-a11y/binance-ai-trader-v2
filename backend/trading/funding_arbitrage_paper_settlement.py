"""资金费率套利模拟结算调度器。

只处理已发生的公开资金费结算事件，并通过独立模拟账本记账。
事件先写入历史SQLite，再以稳定事件ID结算；不访问账户接口或下单端点。
"""
from __future__ import annotations

import math
import time

from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.funding_arbitrage_market_data import (
    get_historical_funding_settlement_events_paginated,
)



def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


class FundingArbitragePaperSettlementScheduler:
    """按持仓会计游标补记实际资金费，重复事件由账本ID幂等保护。"""

    def __init__(
        self,
        paper_trader,
        history_store,
        *,
        event_fetcher=None,
        clock=None,
        max_events_per_cycle=50,
    ):
        if not isinstance(paper_trader, FundingArbitragePaperTrader):
            raise ValueError("只允许FundingArbitragePaperTrader独立模拟账户")
        if not isinstance(history_store, FundingArbitrageHistoryStore):
            raise ValueError("history_store必须是FundingArbitrageHistoryStore")
        if (
            isinstance(max_events_per_cycle, bool)
            or not isinstance(max_events_per_cycle, int)
            or not 1 <= max_events_per_cycle <= 200
        ):
            raise ValueError("max_events_per_cycle必须在1到50之间")
        enforce_paper_only_mode()
        self.paper_trader = paper_trader
        self.history_store = history_store
        self.event_fetcher = event_fetcher or get_historical_funding_settlement_events_paginated
        self.clock = clock or time.time_ns
        if not callable(self.event_fetcher) or not callable(self.clock):
            raise ValueError("event_fetcher和clock必须可调用")
        self.max_events_per_cycle = max_events_per_cycle

    def run_once(self):
        try:
            state = self.paper_trader.get_state()
        except Exception as error:
            return self._result("error", f"读取模拟账户失败：{type(error).__name__}")
        if not isinstance(state, dict):
            return self._result("reconciliation_required", "模拟账户状态格式无效")
        position = state.get("position")
        if position is None:
            return self._result("no_position", "当前没有待结算套利持仓")
        if not isinstance(position, dict):
            return self._result("reconciliation_required", "模拟持仓快照格式无效")
        symbol = position.get("symbol")
        cursor = position.get("last_accounting_timestamp_ms")
        if (
            not isinstance(symbol, str)
            or not symbol.strip()
            or isinstance(cursor, bool)
            or not isinstance(cursor, int)
            or cursor <= 0
        ):
            return self._result("reconciliation_required", "持仓交易对或会计游标无效")
        try:
            now_value = self.clock()
        except Exception as error:
            return self._result("error", f"读取调度时钟失败：{type(error).__name__}")
        if isinstance(now_value, bool) or not isinstance(now_value, int) or now_value <= 0:
            return self._result("error", "调度时钟必须返回正整数毫秒或纳秒")
        now_ms = now_value // 1_000_000 if now_value > 10**15 else now_value
        if now_ms <= cursor:
            return self._result("waiting", "尚未到达新的结算时间窗口")

        try:
            fetched = self.event_fetcher(
                symbol.strip().upper(),
                start_time_ms=cursor + 1,
                end_time_ms=now_ms,
                page_size=min(50, self.max_events_per_cycle),
                max_events=self.max_events_per_cycle,
            )
        except Exception as error:
            return self._result("data_unavailable", f"公开结算事件获取失败：{type(error).__name__}")
        if not isinstance(fetched, dict):
            return self._result("data_unavailable", "公开结算事件响应格式无效")
        if fetched.get("symbol") != symbol.strip().upper():
            return self._result("reconciliation_required", "公开结算事件交易对与当前持仓不匹配")
        if fetched.get("status") == "partial" or fetched.get("has_more") is True:
            return self._result(
                "reconciliation_required",
                "历史结算事件超过单轮分页上限，必须先补齐后再记账",
                next_start_time_ms=fetched.get("next_start_time_ms"),
            )
        if fetched.get("status") != "success":
            return self._result(
                "data_unavailable",
                fetched.get("message", "公开结算事件不可用"),
            )
        events = fetched.get("data")
        if not isinstance(events, list):
            return self._result("reconciliation_required", "公开结算事件列表格式无效")
        if fetched.get("status") == "empty" or not events:
            return self._result("no_new_events", "当前会计区间没有已确认的资金费结算事件")
        # 达到接口上限意味着可能还有未返回事件；不得把截断批次当作完整账期。
        downloaded = fetched.get("downloaded_events", len(events))
        if (
            isinstance(downloaded, bool)
            or not isinstance(downloaded, int)
            or downloaded != len(events)
            or len(events) > self.max_events_per_cycle
        ):
            return self._result(
                "reconciliation_required",
                "分页结算事件数量与响应元数据不一致",
                received=len(events),
            )

        previous_timestamp = cursor
        normalized = []
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                return self._result("reconciliation_required", f"第{index}条结算事件格式无效")
            timestamp = event.get("timestamp_ms")
            rate = event.get("funding_rate")
            mark = event.get("mark_price")
            spot = event.get("spot_price")
            if (
                isinstance(timestamp, bool)
                or not isinstance(timestamp, int)
                or timestamp <= previous_timestamp
                or timestamp > now_ms
                or not _finite_number(rate)
                or abs(float(rate)) > 0.05
                or not _finite_number(mark)
                or mark <= 0
                or not _finite_number(spot)
                or spot <= 0
                or isinstance(event.get("spot_price_timestamp_ms"), bool)
                or not isinstance(event.get("spot_price_timestamp_ms"), int)
                or event.get("spot_price_timestamp_ms") <= 0
                or event.get("spot_price_timestamp_ms") >= timestamp
                or timestamp - event.get("spot_price_timestamp_ms") > 60_000
                or not isinstance(event.get("spot_price_source"), str)
                or not event.get("spot_price_source").strip()
            ):
                return self._result(
                    "reconciliation_required",
                    f"第{index}条结算事件时间、费率或价格无效",
                )
            previous_timestamp = timestamp
            normalized.append(event)

        try:
            self.history_store.record_settlement_events(
                symbol.strip().upper(), normalized
            )
            stored = self.history_store.load_settlement_events(
                symbol.strip().upper(),
                start_time_ms=cursor + 1,
                end_time_ms=now_ms,
            )
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"结算事件历史归档失败：{type(error).__name__}",
            )
        if not isinstance(stored, list) or len(stored) != len(normalized):
            return self._result("reconciliation_required", "归档事件数量与本轮获取数量不一致")

        results = []
        for event in stored:
            event_id = event.get("funding_event_id") if isinstance(event, dict) else None
            if not isinstance(event_id, str) or not event_id:
                return self._result("reconciliation_required", "归档事件缺少稳定资金费事件ID")
            try:
                result = self.paper_trader.settle_funding(
                    funding_rate=event["funding_rate"],
                    mark_price=event["mark_price"],
                    timestamp_ms=event["timestamp_ms"],
                    spot_price=event["spot_price"],
                    funding_event_id=event_id,
                )
            except Exception as error:
                return self._result(
                    "reconciliation_required",
                    f"模拟资金费结算结果未知：{type(error).__name__}",
                    settled=results,
                    failed_event_id=event_id,
                    automatic_retry_allowed=False,
                )
            if not isinstance(result, dict) or result.get("status") != "settled":
                return self._result(
                    "reconciliation_required",
                    "模拟账本拒绝结算，停止处理后续事件",
                    settled=results,
                    failed_event_id=event_id,
                    settlement_result=result,
                    automatic_retry_allowed=False,
                )
            results.append(result)

        try:
            updated_account = self.paper_trader.get_state()
        except Exception as error:
            return self._result(
                "reconciliation_required",
                f"结算后模拟账户快照不可读取：{type(error).__name__}",
                settled=results,
                automatic_retry_allowed=False,
            )
        return self._result(
            "settled",
            "已将全部已归档结算事件记入独立模拟账本",
            symbol=symbol.strip().upper(),
            count=len(results),
            settlements=results,
            account=updated_account,
        )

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
