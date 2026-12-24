"""资金费率套利模拟持仓风险控制器。

只将风险监控结果路由到 PaperTrader 的模拟平仓方法。
行情过期或风险数据无效时不会使用旧价格强行平仓。
"""
import math

from backend.risk.funding_arbitrage_guard import assess_funding_arbitrage_risk
from backend.risk.funding_arbitrage_margin import estimate_funding_arbitrage_margin


def _finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def _positive_number(value):
    return _finite_number(value) and value > 0


class FundingArbitrageRiskController:
    def __init__(self, paper_trader):
        if not callable(getattr(paper_trader, "close_position", None)):
            raise ValueError("必须提供资金费率套利模拟交易器")
        self.paper_trader = paper_trader

    def monitor(
        self,
        *,
        spot_price,
        perpetual_price,
        timestamp_ms,
        spot_data_timestamp_ms,
        perpetual_data_timestamp_ms,
        margin_equity_usdt,
        maintenance_margin_usdt,
        max_basis_deviation_rate=0.01,
        max_leg_notional_mismatch_rate=0.02,
        max_holding_hours=72,
        max_data_age_ms=30_000,
        max_loss_usdt=None,
        estimated_close_fee_rate=0.001,
        estimated_close_slippage_rate=0.0005,
        spot_borrow_available=None,
        margin_assumptions=None,
    ):
        try:
            state = self.paper_trader.get_state()
        except Exception as error:
            return {
                "status": "invalid",
                "decision": "PAUSE_AND_REFRESH",
                "reasons": [f"无法读取模拟账户状态：{type(error).__name__}"],
                "mode": "paper_only",
            }
        if not isinstance(state, dict):
            return {
                "status": "invalid",
                "decision": "PAUSE_AND_REFRESH",
                "reasons": ["模拟账户状态格式无效"],
                "mode": "paper_only",
            }
        position = state.get("position")
        if not state.get("has_open_position") or not isinstance(position, dict):
            return {
                "status": "no_position",
                "decision": "HOLD",
                "mode": "paper_only",
            }

        balance = state.get("balance")
        bankrupt = state.get("bankrupt")
        if (
            not _finite_number(balance)
            or not isinstance(bankrupt, bool)
        ):
            return {
                "status": "invalid",
                "decision": "PAUSE_AND_REFRESH",
                "reasons": ["模拟账户余额或破产状态无效"],
                "mode": "paper_only",
            }
        if bankrupt or balance <= 0:
            if (
                not _positive_number(spot_price)
                or not _positive_number(perpetual_price)
                or isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
                or isinstance(spot_data_timestamp_ms, bool)
                or not isinstance(spot_data_timestamp_ms, int)
                or spot_data_timestamp_ms <= 0
                or isinstance(perpetual_data_timestamp_ms, bool)
                or not isinstance(perpetual_data_timestamp_ms, int)
                or perpetual_data_timestamp_ms <= 0
                or isinstance(max_data_age_ms, bool)
                or not isinstance(max_data_age_ms, int)
                or max_data_age_ms <= 0
                or spot_data_timestamp_ms > timestamp_ms
                or perpetual_data_timestamp_ms > timestamp_ms
                or timestamp_ms - spot_data_timestamp_ms > max_data_age_ms
                or timestamp_ms - perpetual_data_timestamp_ms > max_data_age_ms
            ):
                return {
                    "status": "invalid",
                    "decision": "PAUSE_AND_REFRESH",
                    "reasons": ["账户权益耗尽，但双腿行情无效或过期，拒绝使用旧报价平仓"],
                    "mode": "paper_only",
                }
            close_result = self.paper_trader.close_position(
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_price,
                perpetual_reference_price=perpetual_price,
                reason="paper_account_insolvent_emergency_exit",
            )
            if not isinstance(close_result, dict) or close_result.get("status") != "closed":
                return {
                    "status": "exit_failed",
                    "decision": "EXIT_REQUIRED",
                    "reasons": ["模拟账户权益耗尽或已标记破产"],
                    "action": "none",
                    "close_result": close_result,
                    "mode": "paper_only",
                    "warning": "账户权益耗尽后模拟双腿平仓失败，必须人工对账。",
                }
            return {
                "status": "exited",
                "decision": "EXIT_REQUIRED",
                "reasons": ["模拟账户权益耗尽或已标记破产"],
                "action": "paper_position_closed",
                "close_result": close_result,
                "mode": "paper_only",
            }

        if spot_borrow_available is not None and not isinstance(spot_borrow_available, bool):
            return {
                "status": "invalid",
                "decision": "PAUSE_AND_REFRESH",
                "reasons": ["现货借币可用状态必须为布尔值或None"],
                "mode": "paper_only",
            }


        margin_estimate = None
        if margin_assumptions is not None:
            if not isinstance(margin_assumptions, dict):
                return {
                    "status": "invalid",
                    "decision": "PAUSE_AND_REFRESH",
                    "reasons": ["保证金假设必须为对象"],
                    "mode": "paper_only",
                }
            required_margin_keys = {
                "spot_collateral_rate",
                "perpetual_initial_margin_rate",
                "perpetual_maintenance_margin_rate",
            }
            allowed_margin_keys = required_margin_keys | {
                "additional_buffer_rate",
                "minimum_maintenance_coverage",
            }
            if (
                not required_margin_keys.issubset(margin_assumptions)
                or not set(margin_assumptions).issubset(allowed_margin_keys)
            ):
                return {
                    "status": "invalid",
                    "decision": "PAUSE_AND_REFRESH",
                    "reasons": ["保证金假设缺少必需字段或包含未知字段"],
                    "mode": "paper_only",
                }
            margin_estimate = estimate_funding_arbitrage_margin(
                position,
                spot_price=spot_price,
                perpetual_price=perpetual_price,
                account_equity_usdt=margin_equity_usdt,
                **margin_assumptions,
            )
            if margin_estimate.get("status") != "success":
                return {
                    "status": "invalid",
                    "decision": "PAUSE_AND_REFRESH",
                    "reasons": [margin_estimate.get("reason", "保证金估算失败")],
                    "margin_estimate": margin_estimate,
                    "mode": "paper_only",
                }
            maintenance_margin_usdt = margin_estimate[
                "maintenance_margin_estimate_usdt"
            ]

        risk = assess_funding_arbitrage_risk(
            position,
            spot_price=spot_price,
            perpetual_price=perpetual_price,
            timestamp_ms=timestamp_ms,
            spot_data_timestamp_ms=spot_data_timestamp_ms,
            perpetual_data_timestamp_ms=perpetual_data_timestamp_ms,
            margin_equity_usdt=margin_equity_usdt,
            maintenance_margin_usdt=maintenance_margin_usdt,
            max_basis_deviation_rate=max_basis_deviation_rate,
            max_leg_notional_mismatch_rate=max_leg_notional_mismatch_rate,
            max_holding_hours=max_holding_hours,
            max_data_age_ms=max_data_age_ms,
            max_loss_usdt=max_loss_usdt,
            estimated_close_fee_rate=estimated_close_fee_rate,
            estimated_close_slippage_rate=estimated_close_slippage_rate,
        )

        if (
            margin_estimate is not None
            and margin_estimate.get("decision") != "MARGIN_OK"
            and risk.get("decision") != "PAUSE_AND_REFRESH"
        ):
            risk = {
                **risk,
                "decision": "EXIT_REQUIRED",
                "reasons": list(risk.get("reasons", [])) + [
                    "保证金估算未达到初始权益或维持保证金覆盖要求"
                ],
            }

        if (
            spot_borrow_available is False
            and position.get("spot_side") == "short"
        ):
            if risk.get("decision") == "PAUSE_AND_REFRESH":
                return {
                    **risk,
                    "margin_estimate": margin_estimate,
                    "action": "pause_borrow_recall_exit_until_fresh_quotes",
                    "mode": "paper_only",
                    "warning": "已报告现货借币不可用/召回，但两腿行情无效或过期；不得使用陈旧报价模拟平仓。",
                }
            recall_close = self.paper_trader.handle_spot_borrow_recall(
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_price,
                perpetual_reference_price=perpetual_price,
            )
            if recall_close.get("status") != "closed":
                return {
                    **risk,
                    "margin_estimate": margin_estimate,
                    "status": "exit_failed",
                    "decision": "EXIT_REQUIRED",
                    "action": "none",
                    "close_result": recall_close,
                    "mode": "paper_only",
                    "warning": "借币召回已触发，但模拟双腿平仓失败；仓位仍需人工检查。",
                }
            return {
                **risk,
                "margin_estimate": margin_estimate,
                "status": "exited",
                "decision": "EXIT_REQUIRED",
                "reasons": list(risk.get("reasons", [])) + ["现货借币不可用或收到召回通知"],
                "action": "paper_position_closed",
                "close_result": recall_close,
                "mode": "paper_only",
            }

        if risk.get("decision") != "EXIT_REQUIRED":
            return {
                **risk,
                "margin_estimate": margin_estimate,
                "action": "none",
                "mode": "paper_only",
            }

        close_result = self.paper_trader.close_position(
            timestamp_ms=timestamp_ms,
            spot_reference_price=spot_price,
            perpetual_reference_price=perpetual_price,
            reason="risk_guard_exit: " + "; ".join(risk.get("reasons", [])),
        )
        if close_result.get("status") != "closed":
            return {
                **risk,
                "margin_estimate": margin_estimate,
                "status": "exit_failed",
                "action": "none",
                "close_result": close_result,
                "mode": "paper_only",
                "warning": "风险阈值已触发，但模拟平仓未成功；仓位仍需人工检查。",
            }
        return {
            **risk,
            "margin_estimate": margin_estimate,
            "status": "exited",
            "action": "paper_position_closed",
            "close_result": close_result,
            "mode": "paper_only",
        }
