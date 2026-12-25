"""双腿套利模拟成交协调器。

显式模拟部分成交、单腿失败和紧急撤单/平仓成本。
不连接交易所下单接口；成交比例由测试或模拟撮合器提供。
"""
import math
import threading
import time

from backend.trading.funding_arbitrage_order_state import (
    FundingArbitrageOrderStateMachine,
)
from backend.trading.funding_arbitrage_fill_simulator import (
    simulate_market_order,
)


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _positive(value):
    return _finite_number(value) and value > 0


class FundingArbitrageExecutionCoordinator:
    def __init__(
        self, paper_trader, *, max_leg_mismatch_percent=0.01,
        unified_ledger_adapter=None,
    ):
        if not isinstance(max_leg_mismatch_percent, (int, float)) or isinstance(max_leg_mismatch_percent, bool):
            raise ValueError("双腿偏差阈值必须为有限数字")
        if not _finite_number(max_leg_mismatch_percent) or not 0 <= max_leg_mismatch_percent <= 0.05:
            raise ValueError("双腿偏差阈值必须在0到5%之间")
        if not callable(getattr(paper_trader, "open_position", None)):
            raise ValueError("必须提供套利模拟交易器")
        self.paper_trader = paper_trader
        if unified_ledger_adapter is not None and not callable(
            getattr(unified_ledger_adapter, "list_open_pairs", None)
        ):
            raise ValueError("统一账本适配器必须提供list_open_pairs")
        self.unified_ledger_adapter = unified_ledger_adapter
        self.max_leg_mismatch_percent = float(max_leg_mismatch_percent)
        self.events = []
        self._lock = threading.RLock()

    @staticmethod
    def _reject(reason):
        return {"status": "rejected", "reason": reason, "mode": "paper_only"}

    def execute_open(
        self, candidate, *, timestamp_ms, spot_reference_price,
        perpetual_reference_price, spot_fill_fraction,
        perpetual_fill_fraction, spot_execution_price=None,
        perpetual_execution_price=None, spot_filled_notional_usdt=None,
        perpetual_filled_notional_usdt=None, spot_filled_quantity=None,
        perpetual_filled_quantity=None,
    ):
        """按两腿模拟成交比例开仓；不平衡成交会模拟紧急撤退。"""
        with self._lock:
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("模拟成交时间戳无效")
            for price in (spot_reference_price, perpetual_reference_price):
                if (
                    isinstance(price, bool)
                    or not isinstance(price, (int, float))
                    or not _finite_number(price)
                    or price <= 0
                ):
                    return self._reject("两腿参考价格必须为有限正数")
            for execution_price in (spot_execution_price, perpetual_execution_price):
                if execution_price is not None and (
                    isinstance(execution_price, bool)
                    or not isinstance(execution_price, (int, float))
                    or not _finite_number(execution_price)
                    or execution_price <= 0
                ):
                    return self._reject("两腿实际模拟成交价必须为有限正数")
            fractions = (spot_fill_fraction, perpetual_fill_fraction)
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not _finite_number(value)
                or not 0 <= value <= 1
                for value in fractions
            ):
                return self._reject("两腿成交比例必须是0到1之间的有限数字")
            if not isinstance(candidate, dict) or candidate.get("decision") != "SIMULATED_CANDIDATE" or candidate.get("status") != "eligible":
                return self._reject("候选机会未通过模拟准入")
            if self.unified_ledger_adapter is not None:
                try:
                    readiness = self.unified_ledger_adapter.get_execution_readiness()
                    if (
                        not isinstance(readiness, dict)
                        or readiness.get("new_entries_allowed") is not True
                    ):
                        return {
                            "status": "reconciliation_required",
                            "reason": "统一模拟账本未通过完整性审计，禁止套利开仓",
                            "ledger_readiness": readiness,
                            "mode": "paper_only",
                        }
                    unfinished = self.unified_ledger_adapter.list_open_pairs(limit=100)
                    if not isinstance(unfinished, list):
                        raise ValueError("active pair recovery result is invalid")
                    if unfinished:
                        return {
                            "status": "reconciliation_required",
                            "reason": "统一账本存在未终结双腿组合，必须先恢复或人工对账",
                            "unfinished_pair_count": len(unfinished),
                            "unfinished_pairs": [
                                {
                                    "pair_id": item.get("pair_id"),
                                    "symbol": item.get("symbol"),
                                    "status": item.get("status"),
                                }
                                for item in unfinished if isinstance(item, dict)
                            ],
                            "new_entries_allowed": False,
                            "automatic_retry_allowed": False,
                            "mode": "paper_only",
                        }
                except Exception as error:
                    return {
                        "status": "reconciliation_required",
                        "reason": f"统一账本恢复检查失败：{type(error).__name__}",
                        "new_entries_allowed": False,
                        "automatic_retry_allowed": False,
                        "mode": "paper_only",
                    }
                # The recovery gate is not yet an execution/accounting adapter:
                # do not proceed into the legacy standalone-balance trader.
                return {
                    "status": "unified_ledger_execution_not_integrated",
                    "reason": "统一账本尚未接管双腿成交、资金预留消费、持仓及费用结算；禁止回退到独立套利余额",
                    "new_entries_allowed": False,
                    "automatic_retry_allowed": False,
                    "mode": "paper_only",
                }
            if self.paper_trader.get_state().get("has_open_position"):
                return self._reject("模拟账户已有未平仓套利仓位")
            spot_notional = candidate.get("spot_notional_usdt")
            perp_notional = candidate.get("perpetual_notional_usdt")
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not _finite_number(value) or value <= 0
                for value in (spot_notional, perp_notional)
            ):
                return self._reject("候选双腿名义金额无效")

            account_limit = (
                self.paper_trader.balance
                * self.paper_trader.max_notional_percent
            )
            if max(float(spot_notional), float(perp_notional)) > account_limit:
                return self._reject("候选套利名义金额超过模拟账户上限")
            quantity_mode = (
                spot_filled_quantity is not None
                or perpetual_filled_quantity is not None
            )
            if quantity_mode and (
                spot_filled_quantity is None or perpetual_filled_quantity is None
            ):
                return self._reject("必须同时提供两腿实际成交数量")
            if (spot_filled_notional_usdt is None) != (perpetual_filled_notional_usdt is None):
                return self._reject("必须同时提供两腿实际成交名义金额")
            if quantity_mode and spot_filled_notional_usdt is not None:
                return self._reject("实际成交数量与名义金额不能重复指定")
            if quantity_mode:
                actual_quantities = (
                    spot_filled_quantity,
                    perpetual_filled_quantity,
                )
                if any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not _finite_number(value)
                    or value < 0
                    for value in actual_quantities
                ):
                    return self._reject("两腿实际成交数量必须为有限非负数")
                if any(
                    quantity > float(notional) / float(reference) * 1.05
                    for quantity, notional, reference in (
                        (spot_filled_quantity, spot_notional, spot_reference_price),
                        (perpetual_filled_quantity, perp_notional, perpetual_reference_price),
                    )
                ):
                    return self._reject("两腿实际成交数量超过候选规模上限")
                if (
                    spot_filled_quantity > 0 and spot_execution_price is None
                ) or (
                    perpetual_filled_quantity > 0 and perpetual_execution_price is None
                ):
                    return self._reject("实际成交数量大于零时必须提供对应VWAP")
                spot_filled = float(spot_filled_quantity) * float(spot_execution_price or 0)
                perp_filled = float(perpetual_filled_quantity) * float(perpetual_execution_price or 0)
                if (
                    spot_filled > float(spot_notional) * 1.05
                    or perp_filled > float(perp_notional) * 1.05
                ):
                    return self._reject("两腿实际成交名义金额超过候选规模上限")
            elif spot_filled_notional_usdt is None:
                spot_filled = float(spot_notional) * float(spot_fill_fraction)
                perp_filled = float(perp_notional) * float(perpetual_fill_fraction)
            else:
                actual_notionals = (
                    spot_filled_notional_usdt,
                    perpetual_filled_notional_usdt,
                )
                if any(
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not _finite_number(value)
                    or value < 0
                    for value in actual_notionals
                ):
                    return self._reject("两腿实际成交名义金额必须为有限非负数")
                if (
                    spot_filled_notional_usdt > float(spot_notional) * 1.05
                    or perpetual_filled_notional_usdt > float(perp_notional) * 1.05
                ):
                    return self._reject("两腿实际成交金额超过候选规模上限")
                spot_filled = float(spot_filled_notional_usdt)
                perp_filled = float(perpetual_filled_notional_usdt)
            if not math.isfinite(spot_filled + perp_filled):
                return self._reject("模拟成交名义金额计算溢出")
            if spot_filled == 0 and perp_filled == 0:
                event = {
                    "status": "no_fill", "spot_filled_usdt": 0.0,
                    "perpetual_filled_usdt": 0.0, "mode": "paper_only",
                }
                self.events.append(event)
                return event

            if quantity_mode:
                quantity_denominator = max(
                    float(spot_filled_quantity),
                    float(perpetual_filled_quantity),
                )
                mismatch = (
                    abs(float(spot_filled_quantity) - float(perpetual_filled_quantity))
                    / quantity_denominator
                )
            else:
                mismatch = abs(spot_filled - perp_filled) / max(spot_filled, perp_filled)
            if spot_filled <= 0 or perp_filled <= 0 or mismatch > self.max_leg_mismatch_percent:
                # 保守模拟已成交腿立即按不利滑点退出；估算往返费用及退出滑点。
                fee_rate = self.paper_trader.fee_rate
                slippage_rate = self.paper_trader.slippage_rate
                # 已成交入场和紧急退出均计入费用/滑点，避免低估单腿失败成本。
                emergency_cost = (
                    (spot_filled + perp_filled)
                    * (2 * fee_rate + 2 * slippage_rate)
                )
                ledger_result = self.paper_trader.record_standalone_execution_cost(
                    emergency_cost,
                    reason="unhedged_partial_fill_emergency_unwind",
                    timestamp_ms=timestamp_ms,
                    event_id=f"{candidate.get('symbol', 'unknown')}:{timestamp_ms}:partial_fill_unwind",
                )
                event = {
                    "status": "emergency_unwind" if ledger_result.get("status") == "recorded" else "emergency_unwind_accounting_failed",
                    "reason": "双腿未成交或成交偏差超过阈值，模拟撤退已成交敞口",
                    "spot_filled_usdt": round(spot_filled, 8),
                    "perpetual_filled_usdt": round(perp_filled, 8),
                    "leg_mismatch_percent": round(mismatch * 100, 8),
                    "estimated_emergency_cost_usdt": round(emergency_cost, 8),
                    "ledger_cost_booked_usdt": ledger_result.get("amount_usdt", 0.0),
                    "ledger_result": ledger_result,
                    "position_opened": False,
                    "mode": "paper_only",
                }
                self.events.append(event)
                return event

            # 只保留两腿可匹配的共同名义金额；单腿尾差单独计提
            # 入场+退出费用和滑点，不把它悄悄留成裸露方向敞口。
            if quantity_mode:
                matched_quantity = min(
                    float(spot_filled_quantity),
                    float(perpetual_filled_quantity),
                )
                residual_quantity = abs(
                    float(spot_filled_quantity) - float(perpetual_filled_quantity)
                )
                spot_matched_notional = matched_quantity * float(spot_execution_price)
                perpetual_matched_notional = matched_quantity * float(perpetual_execution_price)
                residual_notional = residual_quantity * (
                    float(spot_execution_price)
                    if spot_filled_quantity > perpetual_filled_quantity
                    else float(perpetual_execution_price)
                )
            else:
                matched_quantity = None
                residual_quantity = None
                spot_matched_notional = min(spot_filled, perp_filled)
                perpetual_matched_notional = min(spot_filled, perp_filled)
                residual_notional = abs(spot_filled - perp_filled)
            matched_notional = min(spot_matched_notional, perpetual_matched_notional)
            scale = min(float(spot_fill_fraction), float(perpetual_fill_fraction))
            scaled_candidate = dict(candidate)
            scaled_candidate["spot_notional_usdt"] = spot_matched_notional
            scaled_candidate["perpetual_notional_usdt"] = perpetual_matched_notional
            result = self.paper_trader.open_position(
                scaled_candidate,
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_reference_price,
                perpetual_reference_price=perpetual_reference_price,
                spot_execution_price=spot_execution_price,
                perpetual_execution_price=perpetual_execution_price,
            )
            if result.get("status") != "opened":
                # 两腿已模拟成交但账户拒绝接管时，不能只返回rejected：
                # 必须将已成交敞口按往返费用/滑点估算紧急退出并记入独立流水。
                emergency_cost = (
                    (spot_filled + perp_filled)
                    * (
                        2 * self.paper_trader.fee_rate
                        + 2 * self.paper_trader.slippage_rate
                    )
                )
                ledger = self.paper_trader.record_standalone_execution_cost(
                    emergency_cost,
                    reason="filled_legs_rejected_by_paper_account",
                    timestamp_ms=timestamp_ms,
                    event_id=f"{candidate.get('symbol', 'unknown')}:{timestamp_ms}:paper_account_reject",
                )
                event = {
                    "status": (
                        "emergency_unwind"
                        if ledger.get("status") == "recorded"
                        else "emergency_unwind_accounting_failed"
                    ),
                    "reason": result.get("reason", "模拟账户拒绝接管已成交双腿"),
                    "spot_filled_usdt": round(spot_filled, 8),
                    "perpetual_filled_usdt": round(perp_filled, 8),
                    "estimated_emergency_cost_usdt": round(emergency_cost, 8),
                    "ledger_result": ledger,
                    "position_opened": False,
                    "mode": "paper_only",
                }
                self.events.append(event)
                return event
            residual_cost = residual_notional * (
                2 * self.paper_trader.fee_rate
                + 2 * self.paper_trader.slippage_rate
            )
            if residual_cost > 0:
                adjustment = self.paper_trader.record_execution_adjustment_cost(
                    residual_cost,
                    reason="partial_fill_residual_emergency_unwind",
                    event_id=f"{candidate.get('symbol', 'unknown')}:{timestamp_ms}:residual_adjustment",
                )
                if adjustment.get("status") != "recorded":
                    unwind = self.paper_trader.close_position(
                        timestamp_ms=timestamp_ms + 1,
                        spot_reference_price=spot_reference_price,
                        perpetual_reference_price=perpetual_reference_price,
                        reason="residual_cost_booking_failed",
                    )
                    account_state = self.paper_trader.get_state()
                    position_still_open = bool(
                        account_state.get("has_open_position")
                    )
                    event = {
                        "status": (
                            "emergency_unwind_failed"
                            if position_still_open
                            else "emergency_unwind"
                        ),
                        "reason": adjustment.get("reason", "尾差成本记账失败"),
                        "position_opened": position_still_open,
                        "unwind_status": unwind.get("status"),
                        "account_state": account_state,
                        "mode": "paper_only",
                    }
                    self.events.append(event)
                    return event
            event = {
                "status": "opened",
                "fill_fraction": round(scale, 8),
                "matched_notional_usdt": round(matched_notional, 8),
                "matched_spot_notional_usdt": round(spot_matched_notional, 8),
                "matched_perpetual_notional_usdt": round(perpetual_matched_notional, 8),
                "matched_base_quantity": (
                    round(matched_quantity, 12)
                    if matched_quantity is not None else None
                ),
                "residual_base_quantity": (
                    round(residual_quantity, 12)
                    if residual_quantity is not None else None
                ),
                "spot_filled_usdt": round(spot_filled, 8),
                "perpetual_filled_usdt": round(perp_filled, 8),
                "residual_unhedged_notional_usdt": round(residual_notional, 8),
                "estimated_residual_unwind_cost_usdt": round(residual_cost, 8),
                "residual_unwind_cost_booked": round(residual_cost, 8),
                "paper_trade": result,
                "mode": "paper_only",
            }
            self.events.append(event)
            return event

    def _book_order_state_unwind(self, state, *, timestamp_ms, reason):
        """对状态机中已成交但无法安全接管的两腿记入紧急退出成本。"""
        if (
            isinstance(timestamp_ms, bool)
            or not isinstance(timestamp_ms, int)
            or timestamp_ms <= 0
        ):
            return self._reject("紧急退出记账时间戳无效")
        spot_leg = state["legs"]["spot"]
        perp_leg = state["legs"]["perpetual"]
        spot_filled = (
            spot_leg["filled_quantity"] * spot_leg["average_fill_price"]
            if spot_leg["filled_quantity"] > 0 else 0.0
        )
        perp_filled = (
            perp_leg["filled_quantity"] * perp_leg["average_fill_price"]
            if perp_leg["filled_quantity"] > 0 else 0.0
        )
        if not math.isfinite(spot_filled + perp_filled):
            return self._reject("状态机成交名义金额计算溢出")
        emergency_cost = (spot_filled + perp_filled) * (
            2 * self.paper_trader.fee_rate
            + 2 * self.paper_trader.slippage_rate
        )
        ledger = self.paper_trader.record_standalone_execution_cost(
            emergency_cost,
            reason=reason,
            timestamp_ms=timestamp_ms,
            event_id=f"{state.get('symbol', 'unknown')}:{timestamp_ms}:{reason}",
        )
        event = {
            "status": "emergency_unwind" if ledger.get("status") == "recorded" else "emergency_unwind_accounting_failed",
            "source": "order_state_machine",
            "reason": reason,
            "spot_filled_usdt": round(spot_filled, 8),
            "perpetual_filled_usdt": round(perp_filled, 8),
            "estimated_emergency_cost_usdt": round(emergency_cost, 8),
            "ledger_result": ledger,
            "position_opened": False,
            "mode": "paper_only",
        }
        with self._lock:
            self.events.append(event)
        return event



    def execute_from_public_order_books(
        self,
        candidate,
        *,
        limit=100,
        max_receive_skew_ms=1500,
        max_book_age_ms=1500,
        max_slippage_bps=25.0,
        max_levels=100,
        arrival_latency_ms=0,
        latency_slippage_bps_per_100ms=0.0,
        pre_arrival_depth_consumption_fraction=0.0,
        repair_order_books=None,
        max_repair_attempts=2,
    ):
        """拉取并行公开盘口并执行纸面深度撮合，可选使用调用方新快照做有界修复。"""
        from backend.market_data.funding_arbitrage_market_data import (
            get_funding_arbitrage_order_books,
        )

        symbol = candidate.get("symbol") if isinstance(candidate, dict) else None
        books = get_funding_arbitrage_order_books(
            symbol,
            limit=limit,
            max_receive_skew_ms=max_receive_skew_ms,
        )
        if books.get("status") != "success":
            return {
                **self._reject("无法取得同步且有效的现货/永续公开盘口"),
                "market_data": books,
            }
        execution_time_ms = int(time.time() * 1000)
        result = self.execute_from_order_books(
            candidate,
            timestamp_ms=execution_time_ms,
            spot_order_book=books["spot"],
            perpetual_order_book=books["perpetual"],
            max_book_age_ms=max_book_age_ms,
            max_slippage_bps=max_slippage_bps,
            max_levels=max_levels,
            arrival_latency_ms=arrival_latency_ms,
            latency_slippage_bps_per_100ms=latency_slippage_bps_per_100ms,
            pre_arrival_depth_consumption_fraction=pre_arrival_depth_consumption_fraction,
            repair_order_books=repair_order_books,
            max_repair_attempts=max_repair_attempts,
        )
        return {
            **result,
            "market_data_receive_skew_ms": books["receive_skew_ms"],
            "execution_timestamp_ms": execution_time_ms,
            "execution_source": "binance_public_order_books_paper_only",
        }

    @staticmethod
    def _order_book_mid_price(order_book):
        try:
            bid = float(order_book["bids"][0][0])
            ask = float(order_book["asks"][0][0])
        except (KeyError, IndexError, TypeError, ValueError, OverflowError):
            return None
        if not _positive(bid) or not _positive(ask) or bid >= ask:
            return None
        midpoint = bid / 2 + ask / 2
        return midpoint if _positive(midpoint) else None

    @staticmethod
    def _merge_repair_fill(fill, repair_fill, *, attempts):
        original_quantity = fill["filled_quantity"]
        repair_quantity = repair_fill["filled_quantity"]
        combined_quantity = original_quantity + repair_quantity
        if (
            not _finite_number(combined_quantity)
            or combined_quantity <= 0
            or not _positive(repair_fill.get("average_fill_price"))
        ):
            return False
        original_price = fill.get("average_fill_price") or 0.0
        combined_notional = (
            original_quantity * original_price
            + repair_quantity * repair_fill["average_fill_price"]
        )
        if not _finite_number(combined_notional):
            return False
        average_price = combined_notional / combined_quantity
        if not _positive(average_price):
            return False
        target_quantity = fill["target_quantity"]
        remaining = max(0.0, target_quantity - combined_quantity)
        fill["filled_quantity"] = combined_quantity
        fill["filled_notional_usdt"] = combined_notional
        fill["average_fill_price"] = average_price
        fill["fill_ratio"] = min(1.0, combined_quantity / target_quantity)
        fill["unfilled_quantity"] = remaining
        fill["unfilled_notional_usdt"] = remaining * fill["mid_price"]
        fill["status"] = (
            "filled" if remaining <= max(1e-12, target_quantity * 1e-9)
            else "partial"
        )
        fill["levels_used"] = fill.get("levels_used", 0) + repair_fill.get("levels_used", 0)
        fill["repair_attempts"] = list(attempts)
        fill["market_impact_bps"] = (
            (average_price / fill["mid_price"] - 1) * 10_000
            if fill["side"] == "BUY"
            else (1 - average_price / fill["mid_price"]) * 10_000
        )
        return _finite_number(fill["market_impact_bps"])

    def execute_from_order_books(
        self,
        candidate,
        *,
        timestamp_ms,
        spot_order_book,
        perpetual_order_book,
        max_book_age_ms=1500,
        max_slippage_bps=25.0,
        max_levels=100,
        arrival_latency_ms=0,
        latency_slippage_bps_per_100ms=0.0,
        pre_arrival_depth_consumption_fraction=0.0,
        repair_order_books=None,
        max_repair_attempts=2,
    ):
        """撮合双腿订单簿；单腿落后时只按新快照做有界修复，失败则撤退。"""
        if (
            isinstance(timestamp_ms, bool)
            or not isinstance(timestamp_ms, int)
            or timestamp_ms <= 0
        ):
            return self._reject("模拟成交时间戳无效")
        if (
            isinstance(max_repair_attempts, bool)
            or not isinstance(max_repair_attempts, int)
            or not 0 <= max_repair_attempts <= 3
        ):
            return self._reject("单腿修复次数必须在0到3次之间")
        if repair_order_books is None:
            repair_order_books = []
        if (
            not isinstance(repair_order_books, list)
            or len(repair_order_books) > max_repair_attempts
        ):
            return self._reject("单腿修复快照必须是有序、有效的双腿快照列表")
        previous_repair_timestamp = timestamp_ms
        for item in repair_order_books:
            if (
                not isinstance(item, dict)
                or isinstance(item.get("timestamp_ms"), bool)
                or not isinstance(item.get("timestamp_ms"), int)
                or item["timestamp_ms"] <= previous_repair_timestamp
                or not isinstance(item.get("spot"), dict)
                or not isinstance(item.get("perpetual"), dict)
            ):
                return self._reject("单腿修复快照必须是有序、有效的双腿快照列表")
            previous_repair_timestamp = item["timestamp_ms"]
        if not isinstance(candidate, dict):
            return self._reject("套利候选数据格式无效")
        direction = candidate.get("direction")
        if direction == "spot_long_perpetual_short":
            spot_side, perpetual_side = "BUY", "SELL"
        elif direction == "spot_short_perpetual_long":
            spot_side, perpetual_side = "SELL", "BUY"
        else:
            return self._reject("不支持的套利方向")
        spot_target = candidate.get("spot_notional_usdt")
        perpetual_target = candidate.get("perpetual_notional_usdt")
        if not _positive(spot_target) or not _positive(perpetual_target):
            return self._reject("候选双腿名义金额无效")
        spot_fill = simulate_market_order(
            spot_order_book,
            side=spot_side,
            notional_usdt=spot_target,
            now_ms=timestamp_ms,
            max_age_ms=max_book_age_ms,
            max_slippage_bps=max_slippage_bps,
            max_levels=max_levels,
            arrival_latency_ms=arrival_latency_ms,
            latency_slippage_bps_per_100ms=latency_slippage_bps_per_100ms,
            pre_arrival_depth_consumption_fraction=pre_arrival_depth_consumption_fraction,
        )
        perpetual_fill = simulate_market_order(
            perpetual_order_book,
            side=perpetual_side,
            notional_usdt=perpetual_target,
            now_ms=timestamp_ms,
            max_age_ms=max_book_age_ms,
            max_slippage_bps=max_slippage_bps,
            max_levels=max_levels,
            arrival_latency_ms=arrival_latency_ms,
            latency_slippage_bps_per_100ms=latency_slippage_bps_per_100ms,
            pre_arrival_depth_consumption_fraction=pre_arrival_depth_consumption_fraction,
        )
        if spot_fill.get("status") == "rejected" or perpetual_fill.get("status") == "rejected":
            return {
                **self._reject("任一腿订单簿快照无效，双腿均不执行模拟撮合"),
                "spot_fill": spot_fill,
                "perpetual_fill": perpetual_fill,
            }
        repair_attempts = []
        final_timestamp_ms = timestamp_ms
        for repair_snapshot in repair_order_books:
            spot_quantity = spot_fill["filled_quantity"]
            perpetual_quantity = perpetual_fill["filled_quantity"]
            if spot_quantity == perpetual_quantity:
                break
            underfilled_leg = "spot" if spot_quantity < perpetual_quantity else "perpetual"
            underfilled_fill = spot_fill if underfilled_leg == "spot" else perpetual_fill
            other_quantity = perpetual_quantity if underfilled_leg == "spot" else spot_quantity
            target_match_quantity = min(
                spot_fill["target_quantity"], perpetual_fill["target_quantity"]
            )
            desired_quantity = min(target_match_quantity, other_quantity)
            deficit = max(0.0, desired_quantity - underfilled_fill["filled_quantity"])
            if deficit <= max(1e-12, target_match_quantity * 1e-9):
                break
            repair_book = repair_snapshot[underfilled_leg]
            repair_mid = self._order_book_mid_price(repair_book)
            repair_time = repair_snapshot["timestamp_ms"]
            if repair_mid is None:
                repair_attempts.append({
                    "attempt": len(repair_attempts) + 1,
                    "leg": underfilled_leg,
                    "timestamp_ms": repair_time,
                    "status": "rejected",
                    "reason": "修复订单簿中间价无效",
                })
                continue
            repair_notional = deficit * repair_mid
            if not _positive(repair_notional):
                repair_attempts.append({
                    "attempt": len(repair_attempts) + 1,
                    "leg": underfilled_leg,
                    "timestamp_ms": repair_time,
                    "status": "rejected",
                    "reason": "修复名义金额无效",
                })
                continue
            repair_fill = simulate_market_order(
                repair_book,
                side=spot_side if underfilled_leg == "spot" else perpetual_side,
                notional_usdt=repair_notional,
                now_ms=repair_time,
                max_age_ms=max_book_age_ms,
                max_slippage_bps=max_slippage_bps,
                max_levels=max_levels,
                arrival_latency_ms=arrival_latency_ms,
                latency_slippage_bps_per_100ms=latency_slippage_bps_per_100ms,
                pre_arrival_depth_consumption_fraction=pre_arrival_depth_consumption_fraction,
            )
            attempt = {
                "attempt": len(repair_attempts) + 1,
                "leg": underfilled_leg,
                "timestamp_ms": repair_time,
                "status": repair_fill.get("status"),
                "filled_quantity": repair_fill.get("filled_quantity", 0.0),
                "reason": repair_fill.get("reason"),
            }
            repair_attempts.append(attempt)
            final_timestamp_ms = max(final_timestamp_ms, repair_time)
            repair_quantity = repair_fill.get("filled_quantity", 0.0)
            if (
                repair_fill.get("status") == "rejected"
                or not _finite_number(repair_quantity)
                or repair_quantity <= 0
            ):
                continue
            if repair_quantity > deficit + max(1e-12, deficit * 1e-9):
                attempt["status"] = "rejected"
                attempt["reason"] = "修复成交数量超过目标缺口，拒绝引入反向单腿敞口"
                continue
            if not self._merge_repair_fill(
                underfilled_fill, repair_fill, attempts=repair_attempts
            ):
                attempt["status"] = "rejected"
                attempt["reason"] = "修复成交合并计算无效"
                continue

        spot_ratio = (
            spot_fill["filled_quantity"] / spot_fill["target_quantity"]
            if spot_fill["target_quantity"] > 0 else 0.0
        )
        perpetual_ratio = (
            perpetual_fill["filled_quantity"] / perpetual_fill["target_quantity"]
            if perpetual_fill["target_quantity"] > 0 else 0.0
        )
        result = self.execute_open(
            candidate,
            timestamp_ms=final_timestamp_ms,
            spot_reference_price=spot_fill["mid_price"],
            perpetual_reference_price=perpetual_fill["mid_price"],
            spot_fill_fraction=min(1.0, spot_ratio),
            perpetual_fill_fraction=min(1.0, perpetual_ratio),
            spot_execution_price=spot_fill["average_fill_price"],
            perpetual_execution_price=perpetual_fill["average_fill_price"],
            spot_filled_quantity=spot_fill["filled_quantity"],
            perpetual_filled_quantity=perpetual_fill["filled_quantity"],
        )
        quantity_denominator = max(
            spot_fill["filled_quantity"], perpetual_fill["filled_quantity"]
        )
        remaining_mismatch = (
            abs(spot_fill["filled_quantity"] - perpetual_fill["filled_quantity"])
            / quantity_denominator
            if quantity_denominator > 0 else 0.0
        )
        return {
            **result,
            "spot_fill": spot_fill,
            "perpetual_fill": perpetual_fill,
            "execution_source": "latency_aware_order_book_stress_simulation_with_bounded_repair",
            "repair_policy": "underfilled_leg_first",
            "max_repair_attempts": max_repair_attempts,
            "repair_attempts": repair_attempts,
            "repair_attempt_count": len(repair_attempts),
            "repair_remaining_mismatch_percent": remaining_mismatch * 100,
            "repair_exhausted": bool(repair_attempts) and (
                remaining_mismatch > self.max_leg_mismatch_percent
            ),
        }

    def execute_from_order_state(
        self,
        candidate,
        order_state_machine,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
    ):
        """对订单终态执行持久化一次性结算，重复调用只返回缓存结果。"""
        if not isinstance(order_state_machine, FundingArbitrageOrderStateMachine):
            return self._reject("订单状态机类型无效")
        state = order_state_machine.get_state()
        if (
            isinstance(timestamp_ms, bool)
            or not isinstance(timestamp_ms, int)
            or timestamp_ms <= 0
        ):
            return self._reject("模拟成交时间戳无效")
        if state.get("aggregate_status") not in {
            "HEDGED_FILLED",
            "CLOSED_NO_FILL",
            "EMERGENCY_UNWIND_REQUIRED",
        }:
            return self._execute_from_order_state_once(
                candidate,
                order_state_machine,
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_reference_price,
                perpetual_reference_price=perpetual_reference_price,
            )

        claim = order_state_machine.claim_execution()
        if claim.get("status") == "completed":
            return {
                **claim["result"],
                "idempotent_replay": True,
            }
        if claim.get("status") != "claimed":
            return {
                **self._reject(
                    claim.get("reason", "该订单终态正在处理，禁止重复执行")
                ),
                "status": (
                    "recovery_required"
                    if claim.get("status") == "in_progress"
                    else "rejected"
                ),
                "execution_state": claim.get("status"),
                "automatic_replay_allowed": False,
            }

        before = None
        begin = getattr(self.paper_trader, "_begin_order_execution_transaction", None)
        finish = getattr(self.paper_trader, "_finish_order_execution_transaction", None)
        if callable(begin) and callable(finish):
            try:
                before = begin()
            except Exception as exc:
                return {
                    "status": "recovery_required",
                    "reason": f"无法启动账户/订单原子结算：{exc}",
                    "execution_state": "processing",
                    "automatic_replay_allowed": False,
                    "mode": "paper_only",
                }

        try:
            result = self._execute_from_order_state_once(
                candidate,
                order_state_machine,
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_reference_price,
                perpetual_reference_price=perpetual_reference_price,
            )
        except Exception as exc:
            abort = getattr(self.paper_trader, "_abort_order_execution_transaction", None)
            if before is not None and callable(abort):
                abort(before)
            return {
                "status": "recovery_required",
                "reason": f"订单终态模拟执行异常：{exc}",
                "execution_state": "processing",
                "automatic_replay_allowed": False,
                "mode": "paper_only",
            }

        if before is not None and callable(finish):
            completed = finish(order_state_machine, result, before)
        else:
            completed = order_state_machine.complete_execution(result)
        if completed.get("status") != "completed":
            return {
                "status": "recovery_required",
                "reason": completed.get("reason", "账户与订单执行结果无法原子持久化"),
                "underlying_result": result,
                "execution_state": "processing",
                "automatic_replay_allowed": False,
                "mode": "paper_only",
            }
        return result

    def _execute_from_order_state_once(
        self,
        candidate,
        order_state_machine,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
    ):
        """根据双腿模拟订单状态机结果路由开仓、等待或紧急退出。"""
        if not isinstance(order_state_machine, FundingArbitrageOrderStateMachine):
            return self._reject("订单状态机类型无效")
        state = order_state_machine.get_state()
        if not isinstance(candidate, dict) or candidate.get("symbol") != state.get("symbol"):
            if any(leg["filled_quantity"] > 0 for leg in state["legs"].values()):
                return self._book_order_state_unwind(
                    state, timestamp_ms=timestamp_ms,
                    reason="order_state_candidate_symbol_mismatch",
                )
            return self._reject("订单状态机与套利候选交易对不匹配")
        if (
            isinstance(timestamp_ms, bool)
            or not isinstance(timestamp_ms, int)
            or timestamp_ms <= 0
        ):
            return self._reject("模拟成交时间戳无效")

        expected_sides = (
            ("BUY", "SELL")
            if candidate.get("direction") == "spot_long_perpetual_short"
            else ("SELL", "BUY")
            if candidate.get("direction") == "spot_short_perpetual_long"
            else None
        )
        if expected_sides is None or (
            state["legs"]["spot"]["side"],
            state["legs"]["perpetual"]["side"],
        ) != expected_sides:
            if any(leg["filled_quantity"] > 0 for leg in state["legs"].values()):
                return self._book_order_state_unwind(
                    state, timestamp_ms=timestamp_ms,
                    reason="order_state_candidate_direction_mismatch",
                )
            return self._reject("模拟订单双腿方向与套利候选不匹配")

        latest_order_update = max(
            (
                leg["updated_at_ms"]
                for leg in state["legs"].values()
                if leg["updated_at_ms"] is not None
            ),
            default=state["created_at_ms"],
        )
        if timestamp_ms < latest_order_update:
            return self._reject("模拟执行时间早于最新订单回报")
        spot_leg = state["legs"]["spot"]
        perp_leg = state["legs"]["perpetual"]
        spot_target = candidate.get("spot_notional_usdt")
        perp_target = candidate.get("perpetual_notional_usdt")
        if (
            not _positive(spot_target)
            or not _positive(perp_target)
        ):
            if any(leg["filled_quantity"] > 0 for leg in state["legs"].values()):
                return self._book_order_state_unwind(
                    state, timestamp_ms=timestamp_ms,
                    reason="order_state_candidate_notional_invalid",
                )
            return self._reject("候选双腿名义金额无效")

        spot_filled_notional = (
            spot_leg["filled_quantity"] * spot_leg["average_fill_price"]
            if spot_leg["filled_quantity"] > 0 else 0.0
        )
        perp_filled_notional = (
            perp_leg["filled_quantity"] * perp_leg["average_fill_price"]
            if perp_leg["filled_quantity"] > 0 else 0.0
        )
        spot_fraction = spot_filled_notional / spot_target
        perp_fraction = perp_filled_notional / perp_target
        if (
            not math.isfinite(spot_fraction)
            or not math.isfinite(perp_fraction)
            or spot_fraction > 1.05
            or perp_fraction > 1.05
        ):
            if spot_filled_notional > 0 or perp_filled_notional > 0:
                return self._book_order_state_unwind(
                    state, timestamp_ms=timestamp_ms,
                    reason="order_state_fill_exceeds_candidate_size",
                )
            return self._reject("订单状态机成交名义金额与候选规模严重不符")
        spot_fraction = min(1.0, spot_fraction)
        perp_fraction = min(1.0, perp_fraction)

        aggregate = state["aggregate_status"]
        if aggregate == "HEDGED_FILLED":
            spot_fill_price = spot_leg["average_fill_price"]
            perp_fill_price = perp_leg["average_fill_price"]
            spot_factor = 1 + self.paper_trader.slippage_rate if spot_leg["side"] == "BUY" else 1 - self.paper_trader.slippage_rate
            perp_factor = 1 + self.paper_trader.slippage_rate if perp_leg["side"] == "BUY" else 1 - self.paper_trader.slippage_rate
            opened = self.execute_open(
                candidate,
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_fill_price / spot_factor,
                perpetual_reference_price=perp_fill_price / perp_factor,
                spot_fill_fraction=spot_fraction,
                perpetual_fill_fraction=perp_fraction,
                spot_execution_price=spot_fill_price,
                perpetual_execution_price=perp_fill_price,
                spot_filled_quantity=spot_leg["filled_quantity"],
                perpetual_filled_quantity=perp_leg["filled_quantity"],
            )
            if opened.get("status") != "rejected":
                return opened
            # 订单已经全部成交但模拟账户拒绝接管时，必须记账模拟紧急退出成本。
            return self._book_order_state_unwind(
                state,
                timestamp_ms=timestamp_ms,
                reason="filled_orders_rejected_by_paper_account: "
                + opened.get("reason", "模拟账户拒绝接管已成交双腿"),
            )

        if aggregate == "CLOSED_NO_FILL":
            event = {
                "status": "no_fill",
                "spot_filled_usdt": 0.0,
                "perpetual_filled_usdt": 0.0,
                "source": "order_state_machine",
                "mode": "paper_only",
            }
            with self._lock:
                self.events.append(event)
            return event

        if aggregate == "EMERGENCY_UNWIND_REQUIRED":
            return self._book_order_state_unwind(
                state,
                timestamp_ms=timestamp_ms,
                reason="order_state_machine_unhedged_emergency_unwind",
            )

        if aggregate == "CANCEL_OTHER_LEG_REQUIRED":
            status = "cancel_other_leg_required"
        elif aggregate == "HEDGE_INCOMPLETE":
            status = "awaiting_counterleg_completion"
        else:
            status = "awaiting_order_updates"
        return {
            "status": status,
            "aggregate_order_status": aggregate,
            "spot_filled_usdt": round(spot_filled_notional, 8),
            "perpetual_filled_usdt": round(perp_filled_notional, 8),
            "position_opened": False,
            "mode": "paper_only",
        }

    def get_state(self):
        with self._lock:
            return {
                "mode": "paper_only",
                "event_count": len(self.events),
                "events": [dict(event) for event in self.events],
                "has_open_position": self.paper_trader.get_state().get("has_open_position", False),
            }
