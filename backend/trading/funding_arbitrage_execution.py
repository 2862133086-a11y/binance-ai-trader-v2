"""双腿套利模拟成交协调器。

显式模拟部分成交、单腿失败和紧急撤单/平仓成本。
不连接交易所下单接口；成交比例由测试或模拟撮合器提供。
"""
import math
import threading


class FundingArbitrageExecutionCoordinator:
    def __init__(self, paper_trader, *, max_leg_mismatch_percent=0.01):
        if not isinstance(max_leg_mismatch_percent, (int, float)) or isinstance(max_leg_mismatch_percent, bool):
            raise ValueError("双腿偏差阈值必须为有限数字")
        if not math.isfinite(float(max_leg_mismatch_percent)) or not 0 <= max_leg_mismatch_percent <= 0.05:
            raise ValueError("双腿偏差阈值必须在0到5%之间")
        if not callable(getattr(paper_trader, "open_position", None)):
            raise ValueError("必须提供套利模拟交易器")
        self.paper_trader = paper_trader
        self.max_leg_mismatch_percent = float(max_leg_mismatch_percent)
        self.events = []
        self._lock = threading.RLock()

    @staticmethod
    def _reject(reason):
        return {"status": "rejected", "reason": reason, "mode": "paper_only"}

    def execute_open(
        self, candidate, *, timestamp_ms, spot_reference_price,
        perpetual_reference_price, spot_fill_fraction,
        perpetual_fill_fraction,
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
                    or not math.isfinite(float(price))
                    or price <= 0
                ):
                    return self._reject("两腿参考价格必须为有限正数")
            fractions = (spot_fill_fraction, perpetual_fill_fraction)
            if any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0 <= value <= 1
                for value in fractions
            ):
                return self._reject("两腿成交比例必须是0到1之间的有限数字")
            if not isinstance(candidate, dict) or candidate.get("decision") != "SIMULATED_CANDIDATE" or candidate.get("status") != "eligible":
                return self._reject("候选机会未通过模拟准入")
            if self.paper_trader.get_state().get("has_open_position"):
                return self._reject("模拟账户已有未平仓套利仓位")
            spot_notional = candidate.get("spot_notional_usdt")
            perp_notional = candidate.get("perpetual_notional_usdt")
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or value <= 0
                for value in (spot_notional, perp_notional)
            ):
                return self._reject("候选双腿名义金额无效")

            account_limit = (
                self.paper_trader.balance
                * self.paper_trader.max_notional_percent
            )
            if max(float(spot_notional), float(perp_notional)) > account_limit:
                return self._reject("候选套利名义金额超过模拟账户上限")
            spot_filled = float(spot_notional) * float(spot_fill_fraction)
            perp_filled = float(perp_notional) * float(perpetual_fill_fraction)
            if not math.isfinite(spot_filled + perp_filled):
                return self._reject("模拟成交名义金额计算溢出")
            if spot_filled == 0 and perp_filled == 0:
                event = {
                    "status": "no_fill", "spot_filled_usdt": 0.0,
                    "perpetual_filled_usdt": 0.0, "mode": "paper_only",
                }
                self.events.append(event)
                return event

            denominator = max(spot_filled, perp_filled)
            mismatch = abs(spot_filled - perp_filled) / denominator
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
            matched_notional = min(spot_filled, perp_filled)
            residual_notional = abs(spot_filled - perp_filled)
            scale = matched_notional / max(float(spot_notional), float(perp_notional))
            scaled_candidate = dict(candidate)
            scaled_candidate["spot_notional_usdt"] = matched_notional
            scaled_candidate["perpetual_notional_usdt"] = matched_notional
            result = self.paper_trader.open_position(
                scaled_candidate,
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_reference_price,
                perpetual_reference_price=perpetual_reference_price,
            )
            if result.get("status") != "opened":
                event = {
                    "status": "rejected",
                    "reason": result.get("reason", "模拟账户拒绝开仓"),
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
                )
                if adjustment.get("status") != "recorded":
                    unwind = self.paper_trader.close_position(
                        timestamp_ms=timestamp_ms + 1,
                        spot_reference_price=spot_reference_price,
                        perpetual_reference_price=perpetual_reference_price,
                        reason="residual_cost_booking_failed",
                    )
                    event = {
                        "status": "emergency_unwind",
                        "reason": adjustment.get("reason", "尾差成本记账失败"),
                        "position_opened": False,
                        "unwind_status": unwind.get("status"),
                        "mode": "paper_only",
                    }
                    self.events.append(event)
                    return event
            event = {
                "status": "opened",
                "fill_fraction": round(scale, 8),
                "matched_notional_usdt": round(matched_notional, 8),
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

    def get_state(self):
        with self._lock:
            return {
                "mode": "paper_only",
                "event_count": len(self.events),
                "events": [dict(event) for event in self.events],
                "has_open_position": self.paper_trader.get_state().get("has_open_position", False),
            }
