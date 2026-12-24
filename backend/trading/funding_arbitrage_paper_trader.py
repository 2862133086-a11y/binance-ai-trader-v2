"""双腿资金费率套利专用模拟执行器。

仅使用内存模拟成交，不调用任何交易所下单接口。
现货与永续合约两条腿作为一个原子策略仓位管理。
"""

import copy
import math
import threading


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _positive(value):
    return _number(value) and value > 0


class FundingArbitragePaperTrader:
    """一组现货/永续对冲的保守模拟账户。"""

    def __init__(
        self,
        initial_balance=200.0,
        fee_rate=0.001,
        slippage_rate=0.0005,
        max_notional_percent=0.5,
        max_leg_mismatch_percent=0.01,
        spot_borrow_available=False,
        spot_borrow_rate_per_hour=0.0,
        state_store=None,
        account_key="funding-arbitrage-paper",
    ):
        values = (
            initial_balance,
            fee_rate,
            slippage_rate,
            max_notional_percent,
            max_leg_mismatch_percent,
            spot_borrow_rate_per_hour,
        )
        if not all(_number(value) for value in values):
            raise ValueError("模拟账户参数必须为有限数字")
        if initial_balance <= 0:
            raise ValueError("初始资金必须大于零")
        if not 0 <= fee_rate <= 0.01:
            raise ValueError("手续费率超出允许范围")
        if not 0 <= slippage_rate <= 0.02:
            raise ValueError("滑点率超出允许范围")
        if not 0 < max_notional_percent <= 0.5:
            raise ValueError("套利名义金额上限必须大于零且不超过账户资金的50%")
        if not 0 <= max_leg_mismatch_percent <= 0.05:
            raise ValueError("双腿名义金额偏差上限无效")
        if spot_borrow_rate_per_hour < 0:
            raise ValueError("借币小时利率不能为负数")
        if not isinstance(spot_borrow_available, bool):
            raise ValueError("借币可用性必须是布尔值")

        self.initial_balance = float(initial_balance)
        self.balance = float(initial_balance)
        self.bankrupt = False
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.max_notional_percent = float(max_notional_percent)
        self.max_leg_mismatch_percent = float(max_leg_mismatch_percent)
        self.spot_borrow_available = spot_borrow_available
        self.spot_borrow_rate_per_hour = float(spot_borrow_rate_per_hour)
        self.position = None
        self.history = []
        self.execution_events = []
        self._lock = threading.RLock()
        self._state_store = state_store
        self._account_key = account_key
        self._state_version = 0
        self._defer_persistence = False
        if self._state_store is not None:
            self._restore_or_initialize_persisted_state()


    def _config_snapshot(self):
        return {
            "initial_balance": self.initial_balance,
            "fee_rate": self.fee_rate,
            "slippage_rate": self.slippage_rate,
            "max_notional_percent": self.max_notional_percent,
            "max_leg_mismatch_percent": self.max_leg_mismatch_percent,
            "spot_borrow_available": self.spot_borrow_available,
            "spot_borrow_rate_per_hour": self.spot_borrow_rate_per_hour,
        }

    def _export_persisted_state(self):
        return {
            "schema_version": 1,
            "config": self._config_snapshot(),
            "account": {
                "balance": self.balance,
                "bankrupt": self.bankrupt,
                "position": copy.deepcopy(self.position),
                "history": copy.deepcopy(self.history),
                "execution_events": copy.deepcopy(self.execution_events),
            },
        }

    def _restore_or_initialize_persisted_state(self):
        snapshot = self._state_store.load_snapshot(self._account_key)
        if snapshot is None:
            self._state_version = self._state_store.save_snapshot(
                self._account_key,
                self._export_persisted_state(),
                expected_version=0,
            )
            return
        payload = snapshot.get("state")
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != 1
            or payload.get("config") != self._config_snapshot()
        ):
            raise ValueError("持久化模拟账户配置不匹配或版本不受支持")
        account = payload.get("account")
        if not isinstance(account, dict):
            raise ValueError("持久化模拟账户数据格式无效")
        balance = account.get("balance")
        bankrupt = account.get("bankrupt", False)
        position = account.get("position")
        history = account.get("history")
        events = account.get("execution_events")
        if (
            not _number(balance)
            or not isinstance(bankrupt, bool)
            or (balance < 0 and not bankrupt)
            or (bankrupt and balance >= 0)
            or (position is not None and not isinstance(position, dict))
            or not isinstance(history, list)
            or any(not isinstance(item, dict) for item in history)
            or not isinstance(events, list)
            or any(not isinstance(item, dict) for item in events)
        ):
            raise ValueError("持久化模拟账户数据校验失败")
        self.balance = float(balance)
        self.bankrupt = bankrupt
        self.position = copy.deepcopy(position)
        self.history = copy.deepcopy(history)
        self.execution_events = copy.deepcopy(events)
        self._state_version = snapshot["version"]

    def _capture_mutable_state(self):
        return {
            "balance": self.balance,
            "bankrupt": self.bankrupt,
            "position": copy.deepcopy(self.position),
            "history": copy.deepcopy(self.history),
            "execution_events": copy.deepcopy(self.execution_events),
        }

    def _restore_mutable_state(self, snapshot):
        self.balance = snapshot["balance"]
        self.bankrupt = snapshot["bankrupt"]
        self.position = copy.deepcopy(snapshot["position"])
        self.history = copy.deepcopy(snapshot["history"])
        self.execution_events = copy.deepcopy(snapshot["execution_events"])

    def _begin_order_execution_transaction(self):
        """暂缓本次订单终态操作中的单独账户快照提交，并锁定账户。"""
        self._lock.acquire()
        if self._defer_persistence:
            self._lock.release()
            raise RuntimeError("模拟账户已处于订单原子结算中")
        before = self._capture_mutable_state()
        self._defer_persistence = True
        return before

    def _abort_order_execution_transaction(self, before):
        try:
            self._defer_persistence = False
            self._restore_mutable_state(before)
        finally:
            self._lock.release()

    def _finish_order_execution_transaction(self, order_state_machine, result, before):
        """原子提交账户变更与订单执行结果；失败时恢复内存账户。"""
        try:
            self._defer_persistence = False
            if self._state_store is None:
                completed = order_state_machine.complete_execution(result)
                if completed.get("status") != "completed":
                    self._restore_mutable_state(before)
                return completed
            if getattr(order_state_machine, "_state_store", None) is not self._state_store:
                self._restore_mutable_state(before)
                return {
                    "status": "rejected",
                    "reason": "订单状态与模拟账户未使用同一个SQLite存储，拒绝非原子结算",
                }
            try:
                completed = order_state_machine.complete_execution_with_account(
                    self._state_store,
                    self._account_key,
                    self._export_persisted_state(),
                    expected_account_version=self._state_version,
                    result=result,
                )
                if completed.get("status") != "completed":
                    self._restore_mutable_state(before)
                    return completed
                self._state_version = completed["account_version"]
                return completed
            except Exception as exc:
                self._restore_mutable_state(before)
                return {"status": "rejected", "reason": f"原子结算失败：{exc}"}
        finally:
            self._lock.release()

    def _persist_mutation(self, before):
        if self._defer_persistence:
            return None
        if self._state_store is None:
            return None
        try:
            self._state_version = self._state_store.save_snapshot(
                self._account_key,
                self._export_persisted_state(),
                expected_version=self._state_version,
            )
        except Exception as exc:
            self._restore_mutable_state(before)
            return str(exc)
        return None

    @staticmethod
    def _reject(reason):
        return {"status": "rejected", "reason": reason}

    def open_position(
        self,
        candidate,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
        spot_execution_price=None,
        perpetual_execution_price=None,
    ):
        """根据候选机会开仓；可直接使用订单簿/订单回报的实际模拟成交价。"""
        with self._lock:
            if self.bankrupt or self.balance <= 0:
                return self._reject("套利模拟账户已破产或权益耗尽，禁止新开仓")
            if self.position is not None:
                return self._reject("套利模拟账户已有未平仓策略")
            if not isinstance(candidate, dict):
                return self._reject("套利候选数据格式无效")
            if (
                candidate.get("status") != "eligible"
                or candidate.get("decision") != "SIMULATED_CANDIDATE"
            ):
                return self._reject("候选机会未通过成本筛选")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("开仓时间戳无效")
            if not _positive(spot_reference_price) or not _positive(
                perpetual_reference_price
            ):
                return self._reject("两条腿的参考价格无效")
            if spot_execution_price is not None and not _positive(spot_execution_price):
                return self._reject("现货实际模拟成交价无效")
            if perpetual_execution_price is not None and not _positive(perpetual_execution_price):
                return self._reject("永续实际模拟成交价无效")

            symbol = candidate.get("symbol")
            direction = candidate.get("direction")
            notional = candidate.get("spot_notional_usdt")
            perp_notional = candidate.get("perpetual_notional_usdt")
            if not isinstance(symbol, str) or not symbol.strip():
                return self._reject("候选交易对无效")
            if direction == "spot_long_perpetual_short":
                spot_side, perpetual_side = "long", "short"
            elif direction == "spot_short_perpetual_long":
                spot_side, perpetual_side = "short", "long"
                if not self.spot_borrow_available:
                    return self._reject("模拟账户未确认现货借币可用")
            else:
                return self._reject("不支持的套利方向")
            if not _positive(notional) or not _positive(perp_notional):
                return self._reject("两条腿名义金额无效")

            mismatch = abs(notional - perp_notional) / max(notional, perp_notional)
            if mismatch > self.max_leg_mismatch_percent:
                return self._reject("两条腿名义金额不匹配")
            if notional > self.balance * self.max_notional_percent:
                return self._reject("套利名义金额超过模拟账户上限")

            # 采用不利成交价：买入更贵、卖出更便宜。数量按成交价反算，
            # 确保滑点后两条腿的实际名义金额仍保持对冲，而非只匹配参考价。
            spot_entry = (
                float(spot_execution_price)
                if spot_execution_price is not None
                else spot_reference_price * (
                    1 + self.slippage_rate
                    if spot_side == "long"
                    else 1 - self.slippage_rate
                )
            )
            perp_entry = (
                float(perpetual_execution_price)
                if perpetual_execution_price is not None
                else perpetual_reference_price * (
                    1 + self.slippage_rate
                    if perpetual_side == "long"
                    else 1 - self.slippage_rate
                )
            )
            spot_quantity = notional / spot_entry
            perpetual_quantity = perp_notional / perp_entry
            position_borrow_rate = candidate.get(
                "spot_borrow_rate_per_hour",
                self.spot_borrow_rate_per_hour,
            )
            if not _number(position_borrow_rate) or position_borrow_rate < 0:
                return self._reject("候选现货借币小时利率无效")
            if not _positive(spot_quantity) or not _positive(perpetual_quantity):
                return self._reject("计算得到的两腿数量无效")

            spot_entry_fee = spot_quantity * spot_entry * self.fee_rate
            perp_entry_fee = (
                perpetual_quantity * perp_entry * self.fee_rate
            )
            opening_fees = spot_entry_fee + perp_entry_fee
            if not all(
                _positive(value)
                for value in (spot_entry, perp_entry, spot_quantity, perpetual_quantity)
            ):
                return self._reject("开仓成交计算无效")
            if opening_fees >= self.balance:
                return self._reject("开仓手续费超过模拟账户余额")

            before = self._capture_mutable_state()
            self.position = {
                "symbol": symbol.strip().upper(),
                "direction": direction,
                "spot_side": spot_side,
                "perpetual_side": perpetual_side,
                "spot_quantity": spot_quantity,
                "perpetual_quantity": perpetual_quantity,
                "spot_entry_price": spot_entry,
                "perpetual_entry_price": perp_entry,
                "spot_notional_usdt": spot_quantity * spot_entry,
                "perpetual_notional_usdt": (
                    perpetual_quantity * perp_entry
                ),
                "opening_fees_usdt": opening_fees,
                "funding_income_usdt": 0.0,
                "borrow_cost_usdt": 0.0,
                "spot_borrow_rate_per_hour": float(position_borrow_rate),
                "borrow_rate_events": (
                    [{
                        "start_time_ms": timestamp_ms,
                        "end_time_ms": timestamp_ms,
                        "effective_rate_per_hour": float(position_borrow_rate),
                        "borrow_cost_usdt": 0.0,
                        "source": "candidate_or_paper_account_configuration",
                    }]
                    if spot_side == "short" else []
                ),
                "execution_adjustment_cost_usdt": 0.0,
                "last_accounting_timestamp_ms": timestamp_ms,
                "opened_at_ms": timestamp_ms,
                "funding_events": 0,
            }
            self.balance -= opening_fees
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"模拟开仓持久化失败并已回滚：{persistence_error}")
            return {
                "status": "opened",
                "symbol": self.position["symbol"],
                "spot_side": spot_side,
                "perpetual_side": perpetual_side,
                "spot_quantity": spot_quantity,
                "perpetual_quantity": perpetual_quantity,
                "spot_entry_price": spot_entry,
                "perpetual_entry_price": perp_entry,
                "opening_fees_usdt": round(opening_fees, 8),
                "balance": round(self.balance, 8),
                "mode": "paper_only",
            }

    def settle_funding(
        self, *, funding_rate, mark_price, timestamp_ms, spot_price=None,
        effective_spot_borrow_rate_per_hour=None,
    ):
        """按实际结算费率记账；正负费率均按永续腿方向计算现金流。"""
        with self._lock:
            if self.position is None:
                return self._reject("当前没有待结算套利仓位")
            if not _number(funding_rate) or abs(funding_rate) > 0.05:
                return self._reject("实际资金费率无效或超出安全范围")
            if not _positive(mark_price):
                return self._reject("资金费结算标记价格无效")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= self.position["last_accounting_timestamp_ms"]
            ):
                return self._reject("资金费结算时间戳重复、倒退或无效")

            position = self.position
            if position["spot_side"] == "short" and not _positive(spot_price):
                return self._reject("现货空头资金费结算必须提供有效现货价格以计算借币成本")
            notional = position["perpetual_quantity"] * mark_price
            side_sign = 1 if position["perpetual_side"] == "long" else -1
            cashflow = -float(funding_rate) * side_sign * notional
            elapsed_hours = (
                timestamp_ms - position["last_accounting_timestamp_ms"]
            ) / 3_600_000
            borrow_cost = 0.0
            effective_borrow_rate = position["spot_borrow_rate_per_hour"]
            if position["spot_side"] == "short":
                if effective_spot_borrow_rate_per_hour is not None:
                    if (
                        not _number(effective_spot_borrow_rate_per_hour)
                        or not 0 <= effective_spot_borrow_rate_per_hour <= 1
                    ):
                        return self._reject("本结算区间现货借币有效小时利率无效")
                    effective_borrow_rate = float(effective_spot_borrow_rate_per_hour)
                borrow_cost = (
                    position["spot_quantity"]
                    * spot_price
                    * effective_borrow_rate
                    * elapsed_hours
                )
            elif effective_spot_borrow_rate_per_hour is not None:
                return self._reject("现货多头策略不能提交现货借币利率")
            if not math.isfinite(cashflow) or not math.isfinite(borrow_cost):
                return self._reject("资金费或借币成本计算溢出")

            before = self._capture_mutable_state()
            position["funding_income_usdt"] += cashflow
            position["borrow_cost_usdt"] += borrow_cost
            position["funding_events"] += 1
            if position["spot_side"] == "short":
                previous_accounting_time = position["last_accounting_timestamp_ms"]
                position["spot_borrow_rate_per_hour"] = effective_borrow_rate
                position.setdefault("borrow_rate_events", []).append({
                    "start_time_ms": previous_accounting_time,
                    "end_time_ms": timestamp_ms,
                    "effective_rate_per_hour": effective_borrow_rate,
                    "borrow_cost_usdt": borrow_cost,
                    "source": (
                        "settlement_interval_input"
                        if effective_spot_borrow_rate_per_hour is not None
                        else "last_known_rate"
                    ),
                })
            position["last_accounting_timestamp_ms"] = timestamp_ms
            self.balance += cashflow - borrow_cost
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("资金费结算后账户权益溢出")
            self.bankrupt = self.balance < 0
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"资金费结算持久化失败并已回滚：{persistence_error}")
            return {
                "status": "settled",
                "funding_cashflow_usdt": round(cashflow, 8),
                "borrow_cost_usdt": round(borrow_cost, 8),
                "cumulative_funding_income_usdt": round(
                    position["funding_income_usdt"], 8
                ),
                "balance": round(self.balance, 8),
                "bankrupt": self.bankrupt,
            }

    def record_execution_adjustment_cost(
        self, amount_usdt, *, reason, event_id=None
    ):
        """记录双腿撮合尾差成本；提供事件ID时拒绝重复入账。"""
        with self._lock:
            if event_id is not None and (
                not isinstance(event_id, str) or not event_id.strip()
                or len(event_id) > 256
            ):
                return self._reject("执行调整事件ID无效")
            if event_id is not None:
                existing = next(
                    (item for item in self.execution_events
                     if item.get("event_id") == event_id.strip()),
                    None,
                )
                if existing is not None:
                    return {
                        "status": "recorded",
                        **copy.deepcopy(existing),
                        "idempotent_replay": True,
                    }
            if self.position is None:
                return self._reject("没有可记账的套利仓位")
            if not _number(amount_usdt) or amount_usdt < 0:
                return self._reject("执行调整成本必须是有限非负数字")
            if not isinstance(reason, str) or not reason.strip():
                return self._reject("执行调整成本原因无效")
            amount = float(amount_usdt)
            before = self._capture_mutable_state()
            self.balance -= amount
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("执行调整成本导致账户权益溢出")
            self.bankrupt = self.balance < 0
            self.position["execution_adjustment_cost_usdt"] = (
                self.position.get("execution_adjustment_cost_usdt", 0.0) + amount
            )
            event = {
                "type": "execution_adjustment_cost",
                "event_id": event_id.strip() if event_id is not None else None,
                "timestamp_ms": self.position["last_accounting_timestamp_ms"],
                "amount_usdt": round(amount, 8),
                "reason": reason.strip(),
                "balance_after": round(self.balance, 8),
                "bankrupt": self.bankrupt,
                "mode": "paper_only",
            }
            if event_id is not None:
                self.execution_events.append(event)
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"执行调整成本持久化失败并已回滚：{persistence_error}")
            return {
                "status": "recorded",
                **event,
            }

    def record_standalone_execution_cost(
        self, amount_usdt, *, reason, timestamp_ms, event_id=None
    ):
        """记录未能建立完整对冲仓位时，已成交腿紧急退出的模拟成本。"""
        with self._lock:
            # 独立紧急退出成本可能来自另一个已成交但未被账户接管的模拟订单；
            # 即使账户另有持仓，也必须将该成本单独记账，不与持仓盈亏混淆。
            if not _number(amount_usdt) or amount_usdt < 0:
                return self._reject("独立执行成本必须为有限非负数字")
            if not isinstance(reason, str) or not reason.strip():
                return self._reject("独立执行成本原因无效")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("独立执行成本时间戳无效")
"""双腿资金费率套利专用模拟执行器。

仅使用内存模拟成交，不调用任何交易所下单接口。
现货与永续合约两条腿作为一个原子策略仓位管理。
"""

import copy
import math
import threading


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _positive(value):
    return _number(value) and value > 0


class FundingArbitragePaperTrader:
    """一组现货/永续对冲的保守模拟账户。"""

    def __init__(
        self,
        initial_balance=200.0,
        fee_rate=0.001,
        slippage_rate=0.0005,
        max_notional_percent=0.5,
        max_leg_mismatch_percent=0.01,
        spot_borrow_available=False,
        spot_borrow_rate_per_hour=0.0,
        state_store=None,
        account_key="funding-arbitrage-paper",
    ):
        values = (
            initial_balance,
            fee_rate,
            slippage_rate,
            max_notional_percent,
            max_leg_mismatch_percent,
            spot_borrow_rate_per_hour,
        )
        if not all(_number(value) for value in values):
            raise ValueError("模拟账户参数必须为有限数字")
        if initial_balance <= 0:
            raise ValueError("初始资金必须大于零")
        if not 0 <= fee_rate <= 0.01:
            raise ValueError("手续费率超出允许范围")
        if not 0 <= slippage_rate <= 0.02:
            raise ValueError("滑点率超出允许范围")
        if not 0 < max_notional_percent <= 0.5:
            raise ValueError("套利名义金额上限必须大于零且不超过账户资金的50%")
        if not 0 <= max_leg_mismatch_percent <= 0.05:
            raise ValueError("双腿名义金额偏差上限无效")
        if spot_borrow_rate_per_hour < 0:
            raise ValueError("借币小时利率不能为负数")
        if not isinstance(spot_borrow_available, bool):
            raise ValueError("借币可用性必须是布尔值")

        self.initial_balance = float(initial_balance)
        self.balance = float(initial_balance)
        self.bankrupt = False
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.max_notional_percent = float(max_notional_percent)
        self.max_leg_mismatch_percent = float(max_leg_mismatch_percent)
        self.spot_borrow_available = spot_borrow_available
        self.spot_borrow_rate_per_hour = float(spot_borrow_rate_per_hour)
        self.position = None
        self.history = []
        self.execution_events = []
        self._lock = threading.RLock()
        self._state_store = state_store
        self._account_key = account_key
        self._state_version = 0
        self._defer_persistence = False
        if self._state_store is not None:
            self._restore_or_initialize_persisted_state()


    def _config_snapshot(self):
        return {
            "initial_balance": self.initial_balance,
            "fee_rate": self.fee_rate,
            "slippage_rate": self.slippage_rate,
            "max_notional_percent": self.max_notional_percent,
            "max_leg_mismatch_percent": self.max_leg_mismatch_percent,
            "spot_borrow_available": self.spot_borrow_available,
            "spot_borrow_rate_per_hour": self.spot_borrow_rate_per_hour,
        }

    def _export_persisted_state(self):
        return {
            "schema_version": 1,
            "config": self._config_snapshot(),
            "account": {
                "balance": self.balance,
                "bankrupt": self.bankrupt,
                "position": copy.deepcopy(self.position),
                "history": copy.deepcopy(self.history),
                "execution_events": copy.deepcopy(self.execution_events),
            },
        }

    def _restore_or_initialize_persisted_state(self):
        snapshot = self._state_store.load_snapshot(self._account_key)
        if snapshot is None:
            self._state_version = self._state_store.save_snapshot(
                self._account_key,
                self._export_persisted_state(),
                expected_version=0,
            )
            return
        payload = snapshot.get("state")
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != 1
            or payload.get("config") != self._config_snapshot()
        ):
            raise ValueError("持久化模拟账户配置不匹配或版本不受支持")
        account = payload.get("account")
        if not isinstance(account, dict):
            raise ValueError("持久化模拟账户数据格式无效")
        balance = account.get("balance")
        bankrupt = account.get("bankrupt", False)
        position = account.get("position")
        history = account.get("history")
        events = account.get("execution_events")
        if (
            not _number(balance)
            or not isinstance(bankrupt, bool)
            or (balance < 0 and not bankrupt)
            or (bankrupt and balance >= 0)
            or (position is not None and not isinstance(position, dict))
            or not isinstance(history, list)
            or any(not isinstance(item, dict) for item in history)
            or not isinstance(events, list)
            or any(not isinstance(item, dict) for item in events)
        ):
            raise ValueError("持久化模拟账户数据校验失败")
        self.balance = float(balance)
        self.bankrupt = bankrupt
        self.position = copy.deepcopy(position)
        self.history = copy.deepcopy(history)
        self.execution_events = copy.deepcopy(events)
        self._state_version = snapshot["version"]

    def _capture_mutable_state(self):
        return {
            "balance": self.balance,
            "bankrupt": self.bankrupt,
            "position": copy.deepcopy(self.position),
            "history": copy.deepcopy(self.history),
            "execution_events": copy.deepcopy(self.execution_events),
        }

    def _restore_mutable_state(self, snapshot):
        self.balance = snapshot["balance"]
        self.bankrupt = snapshot["bankrupt"]
        self.position = copy.deepcopy(snapshot["position"])
        self.history = copy.deepcopy(snapshot["history"])
        self.execution_events = copy.deepcopy(snapshot["execution_events"])

    def _begin_order_execution_transaction(self):
        """暂缓本次订单终态操作中的单独账户快照提交，并锁定账户。"""
        self._lock.acquire()
        if self._defer_persistence:
            self._lock.release()
            raise RuntimeError("模拟账户已处于订单原子结算中")
        before = self._capture_mutable_state()
        self._defer_persistence = True
        return before

    def _abort_order_execution_transaction(self, before):
        try:
            self._defer_persistence = False
            self._restore_mutable_state(before)
        finally:
            self._lock.release()

    def _finish_order_execution_transaction(self, order_state_machine, result, before):
        """原子提交账户变更与订单执行结果；失败时恢复内存账户。"""
        try:
            self._defer_persistence = False
            if self._state_store is None:
                completed = order_state_machine.complete_execution(result)
                if completed.get("status") != "completed":
                    self._restore_mutable_state(before)
                return completed
            if getattr(order_state_machine, "_state_store", None) is not self._state_store:
                self._restore_mutable_state(before)
                return {
                    "status": "rejected",
                    "reason": "订单状态与模拟账户未使用同一个SQLite存储，拒绝非原子结算",
                }
            try:
                completed = order_state_machine.complete_execution_with_account(
                    self._state_store,
                    self._account_key,
                    self._export_persisted_state(),
                    expected_account_version=self._state_version,
                    result=result,
                )
                if completed.get("status") != "completed":
                    self._restore_mutable_state(before)
                    return completed
                self._state_version = completed["account_version"]
                return completed
            except Exception as exc:
                self._restore_mutable_state(before)
                return {"status": "rejected", "reason": f"原子结算失败：{exc}"}
        finally:
            self._lock.release()

    def _persist_mutation(self, before):
        if self._defer_persistence:
            return None
        if self._state_store is None:
            return None
        try:
            self._state_version = self._state_store.save_snapshot(
                self._account_key,
                self._export_persisted_state(),
                expected_version=self._state_version,
            )
        except Exception as exc:
            self._restore_mutable_state(before)
            return str(exc)
        return None

    @staticmethod
    def _reject(reason):
        return {"status": "rejected", "reason": reason}

    def open_position(
        self,
        candidate,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
        spot_execution_price=None,
        perpetual_execution_price=None,
    ):
        """根据候选机会开仓；可直接使用订单簿/订单回报的实际模拟成交价。"""
        with self._lock:
            if self.bankrupt or self.balance <= 0:
                return self._reject("套利模拟账户已破产或权益耗尽，禁止新开仓")
            if self.position is not None:
                return self._reject("套利模拟账户已有未平仓策略")
            if not isinstance(candidate, dict):
                return self._reject("套利候选数据格式无效")
            if (
                candidate.get("status") != "eligible"
                or candidate.get("decision") != "SIMULATED_CANDIDATE"
            ):
                return self._reject("候选机会未通过成本筛选")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("开仓时间戳无效")
            if not _positive(spot_reference_price) or not _positive(
                perpetual_reference_price
            ):
                return self._reject("两条腿的参考价格无效")
            if spot_execution_price is not None and not _positive(spot_execution_price):
                return self._reject("现货实际模拟成交价无效")
            if perpetual_execution_price is not None and not _positive(perpetual_execution_price):
                return self._reject("永续实际模拟成交价无效")

            symbol = candidate.get("symbol")
            direction = candidate.get("direction")
            notional = candidate.get("spot_notional_usdt")
            perp_notional = candidate.get("perpetual_notional_usdt")
            if not isinstance(symbol, str) or not symbol.strip():
                return self._reject("候选交易对无效")
            if direction == "spot_long_perpetual_short":
                spot_side, perpetual_side = "long", "short"
            elif direction == "spot_short_perpetual_long":
                spot_side, perpetual_side = "short", "long"
                if not self.spot_borrow_available:
                    return self._reject("模拟账户未确认现货借币可用")
            else:
                return self._reject("不支持的套利方向")
            if not _positive(notional) or not _positive(perp_notional):
                return self._reject("两条腿名义金额无效")

            mismatch = abs(notional - perp_notional) / max(notional, perp_notional)
            if mismatch > self.max_leg_mismatch_percent:
                return self._reject("两条腿名义金额不匹配")
            if notional > self.balance * self.max_notional_percent:
                return self._reject("套利名义金额超过模拟账户上限")

            # 采用不利成交价：买入更贵、卖出更便宜。数量按成交价反算，
            # 确保滑点后两条腿的实际名义金额仍保持对冲，而非只匹配参考价。
            spot_entry = (
                float(spot_execution_price)
                if spot_execution_price is not None
                else spot_reference_price * (
                    1 + self.slippage_rate
                    if spot_side == "long"
                    else 1 - self.slippage_rate
                )
            )
            perp_entry = (
                float(perpetual_execution_price)
                if perpetual_execution_price is not None
                else perpetual_reference_price * (
                    1 + self.slippage_rate
                    if perpetual_side == "long"
                    else 1 - self.slippage_rate
                )
            )
            spot_quantity = notional / spot_entry
            perpetual_quantity = perp_notional / perp_entry
            position_borrow_rate = candidate.get(
                "spot_borrow_rate_per_hour",
                self.spot_borrow_rate_per_hour,
            )
            if not _number(position_borrow_rate) or position_borrow_rate < 0:
                return self._reject("候选现货借币小时利率无效")
            if not _positive(spot_quantity) or not _positive(perpetual_quantity):
                return self._reject("计算得到的两腿数量无效")

            spot_entry_fee = spot_quantity * spot_entry * self.fee_rate
            perp_entry_fee = (
                perpetual_quantity * perp_entry * self.fee_rate
            )
            opening_fees = spot_entry_fee + perp_entry_fee
            if not all(
                _positive(value)
                for value in (spot_entry, perp_entry, spot_quantity, perpetual_quantity)
            ):
                return self._reject("开仓成交计算无效")
            if opening_fees >= self.balance:
                return self._reject("开仓手续费超过模拟账户余额")

            before = self._capture_mutable_state()
            self.position = {
                "symbol": symbol.strip().upper(),
                "direction": direction,
                "spot_side": spot_side,
                "perpetual_side": perpetual_side,
                "spot_quantity": spot_quantity,
                "perpetual_quantity": perpetual_quantity,
                "spot_entry_price": spot_entry,
                "perpetual_entry_price": perp_entry,
                "spot_notional_usdt": spot_quantity * spot_entry,
                "perpetual_notional_usdt": (
                    perpetual_quantity * perp_entry
                ),
                "opening_fees_usdt": opening_fees,
                "funding_income_usdt": 0.0,
                "borrow_cost_usdt": 0.0,
                "spot_borrow_rate_per_hour": float(position_borrow_rate),
                "borrow_rate_events": (
                    [{
                        "start_time_ms": timestamp_ms,
                        "end_time_ms": timestamp_ms,
                        "effective_rate_per_hour": float(position_borrow_rate),
                        "borrow_cost_usdt": 0.0,
                        "source": "candidate_or_paper_account_configuration",
                    }]
                    if spot_side == "short" else []
                ),
                "execution_adjustment_cost_usdt": 0.0,
                "last_accounting_timestamp_ms": timestamp_ms,
                "opened_at_ms": timestamp_ms,
                "funding_events": 0,
            }
            self.balance -= opening_fees
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"模拟开仓持久化失败并已回滚：{persistence_error}")
            return {
                "status": "opened",
                "symbol": self.position["symbol"],
                "spot_side": spot_side,
                "perpetual_side": perpetual_side,
                "spot_quantity": spot_quantity,
                "perpetual_quantity": perpetual_quantity,
                "spot_entry_price": spot_entry,
                "perpetual_entry_price": perp_entry,
                "opening_fees_usdt": round(opening_fees, 8),
                "balance": round(self.balance, 8),
                "mode": "paper_only",
            }

    def settle_funding(
        self, *, funding_rate, mark_price, timestamp_ms, spot_price=None,
        effective_spot_borrow_rate_per_hour=None,
    ):
        """按实际结算费率记账；正负费率均按永续腿方向计算现金流。"""
        with self._lock:
            if self.position is None:
                return self._reject("当前没有待结算套利仓位")
            if not _number(funding_rate) or abs(funding_rate) > 0.05:
                return self._reject("实际资金费率无效或超出安全范围")
            if not _positive(mark_price):
                return self._reject("资金费结算标记价格无效")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= self.position["last_accounting_timestamp_ms"]
            ):
                return self._reject("资金费结算时间戳重复、倒退或无效")

            position = self.position
            if position["spot_side"] == "short" and not _positive(spot_price):
                return self._reject("现货空头资金费结算必须提供有效现货价格以计算借币成本")
            notional = position["perpetual_quantity"] * mark_price
            side_sign = 1 if position["perpetual_side"] == "long" else -1
            cashflow = -float(funding_rate) * side_sign * notional
            elapsed_hours = (
                timestamp_ms - position["last_accounting_timestamp_ms"]
            ) / 3_600_000
            borrow_cost = 0.0
            effective_borrow_rate = position["spot_borrow_rate_per_hour"]
            if position["spot_side"] == "short":
                if effective_spot_borrow_rate_per_hour is not None:
                    if (
                        not _number(effective_spot_borrow_rate_per_hour)
                        or not 0 <= effective_spot_borrow_rate_per_hour <= 1
                    ):
                        return self._reject("本结算区间现货借币有效小时利率无效")
                    effective_borrow_rate = float(effective_spot_borrow_rate_per_hour)
                borrow_cost = (
                    position["spot_quantity"]
                    * spot_price
                    * effective_borrow_rate
                    * elapsed_hours
                )
            elif effective_spot_borrow_rate_per_hour is not None:
                return self._reject("现货多头策略不能提交现货借币利率")
            if not math.isfinite(cashflow) or not math.isfinite(borrow_cost):
                return self._reject("资金费或借币成本计算溢出")

            before = self._capture_mutable_state()
            position["funding_income_usdt"] += cashflow
            position["borrow_cost_usdt"] += borrow_cost
            position["funding_events"] += 1
            if position["spot_side"] == "short":
                previous_accounting_time = position["last_accounting_timestamp_ms"]
                position["spot_borrow_rate_per_hour"] = effective_borrow_rate
                position.setdefault("borrow_rate_events", []).append({
                    "start_time_ms": previous_accounting_time,
                    "end_time_ms": timestamp_ms,
                    "effective_rate_per_hour": effective_borrow_rate,
                    "borrow_cost_usdt": borrow_cost,
                    "source": (
                        "settlement_interval_input"
                        if effective_spot_borrow_rate_per_hour is not None
                        else "last_known_rate"
                    ),
                })
            position["last_accounting_timestamp_ms"] = timestamp_ms
            self.balance += cashflow - borrow_cost
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("资金费结算后账户权益溢出")
            self.bankrupt = self.balance < 0
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"资金费结算持久化失败并已回滚：{persistence_error}")
            return {
                "status": "settled",
                "funding_cashflow_usdt": round(cashflow, 8),
                "borrow_cost_usdt": round(borrow_cost, 8),
                "cumulative_funding_income_usdt": round(
                    position["funding_income_usdt"], 8
                ),
                "balance": round(self.balance, 8),
                "bankrupt": self.bankrupt,
            }

    def record_execution_adjustment_cost(
        self, amount_usdt, *, reason, event_id=None
    ):
        """记录双腿撮合尾差成本；提供事件ID时拒绝重复入账。"""
        with self._lock:
            if event_id is not None and (
                not isinstance(event_id, str) or not event_id.strip()
                or len(event_id) > 256
            ):
                return self._reject("执行调整事件ID无效")
            if event_id is not None:
                existing = next(
                    (item for item in self.execution_events
                     if item.get("event_id") == event_id.strip()),
                    None,
                )
                if existing is not None:
                    return {
                        "status": "recorded",
                        **copy.deepcopy(existing),
                        "idempotent_replay": True,
                    }
            if self.position is None:
                return self._reject("没有可记账的套利仓位")
            if not _number(amount_usdt) or amount_usdt < 0:
                return self._reject("执行调整成本必须是有限非负数字")
            if not isinstance(reason, str) or not reason.strip():
                return self._reject("执行调整成本原因无效")
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("执行调整成本导致账户权益溢出")
            self.bankrupt = self.balance < 0
            self.position["execution_adjustment_cost_usdt"] = (
                self.position.get("execution_adjustment_cost_usdt", 0.0) + amount
            )
            event = {
                "type": "execution_adjustment_cost",
                "event_id": event_id.strip() if event_id is not None else None,
                "timestamp_ms": self.position["last_accounting_timestamp_ms"],
                "amount_usdt": round(amount, 8),
                "reason": reason.strip(),
                "balance_after": round(self.balance, 8),
                "bankrupt": self.bankrupt,
                "mode": "paper_only",
            }
            if event_id is not None:
                self.execution_events.append(event)
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"执行调整成本持久化失败并已回滚：{persistence_error}")
            return {
                "status": "recorded",
                **event,
            }

    def record_standalone_execution_cost(
        self, amount_usdt, *, reason, timestamp_ms, event_id=None
    ):
        """记录未能建立完整对冲仓位时，已成交腿紧急退出的模拟成本。"""
        with self._lock:
            # 独立紧急退出成本可能来自另一个已成交但未被账户接管的模拟订单；
            # 即使账户另有持仓，也必须将该成本单独记账，不与持仓盈亏混淆。
            if not _number(amount_usdt) or amount_usdt < 0:
                return self._reject("独立执行成本必须为有限非负数字")
            if not isinstance(reason, str) or not reason.strip():
                return self._reject("独立执行成本原因无效")
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("独立执行成本时间戳无效")
            if event_id is not None and (
                not isinstance(event_id, str) or not event_id.strip()
                or len(event_id) > 256
            ):
                return self._reject("独立执行事件ID无效")
            if event_id is not None:
                existing = next(
                    (item for item in self.execution_events
                     if item.get("event_id") == event_id.strip()),
                    None,
                )
                if existing is not None:
                    return {
                        "status": "recorded",
                        **copy.deepcopy(existing),
                        "idempotent_replay": True,
                    }
            amount = float(amount_usdt)
            before = self._capture_mutable_state()
            self.balance -= amount
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("独立紧急退出成本导致账户权益溢出")
            self.bankrupt = self.balance < 0
            event = {
                "type": "unhedged_emergency_unwind",
                "timestamp_ms": timestamp_ms,
                "event_id": event_id.strip() if event_id is not None else None,
                "amount_usdt": round(amount, 8),
                "reason": reason.strip(),
                "balance_after": round(self.balance, 8),
                "bankrupt": self.bankrupt,
                "mode": "paper_only",
            }
            self.execution_events.append(event)
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"独立紧急退出成本持久化失败并已回滚：{persistence_error}")
            return {"status": "recorded", **event}

    def handle_spot_borrow_recall(
        self,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
    ):
        """由调用方报告借币召回后，模拟立即平掉现货空头和永续对冲腿。"""
        with self._lock:
            if self.position is None:
                return self.close_position(
                    timestamp_ms=timestamp_ms,
                    spot_reference_price=spot_reference_price,
                    perpetual_reference_price=perpetual_reference_price,
                    reason="spot_borrow_recall",
                )
            if self.position.get("spot_side") != "short":
                return self._reject("当前套利仓位没有现货借币空头")
            return self.close_position(
                timestamp_ms=timestamp_ms,
                spot_reference_price=spot_reference_price,
                perpetual_reference_price=perpetual_reference_price,
                reason="spot_borrow_recall",
            )

    def close_position(
        self,
        *,
        timestamp_ms,
        spot_reference_price,
        perpetual_reference_price,
        reason="manual_paper_close",
    ):
        """以两条腿均可成交为前提原子平仓；任一报价无效则不改变仓位。"""
        with self._lock:
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return self._reject("平仓时间戳重复、倒退或无效")
            if not isinstance(reason, str) or not reason.strip():
                return self._reject("平仓原因无效")
            close_event_id = f"close:{timestamp_ms}:{reason.strip()}"
            for record in reversed(self.history):
                if record.get("close_event_id") == close_event_id:
                    return {
                        "status": "closed",
                        **copy.deepcopy(record),
                        "idempotent_replay": True,
                    }
            if self.position is None:
                return self._reject("当前没有可平仓的套利仓位")
            if timestamp_ms <= self.position["last_accounting_timestamp_ms"]:
                return self._reject("平仓时间戳重复、倒退或无效")
            if not _positive(spot_reference_price) or not _positive(
                perpetual_reference_price
            ):
                return self._reject("两条腿平仓参考价格无效")

            position = self.position
            spot_exit = spot_reference_price * (
                1 - self.slippage_rate
                if position["spot_side"] == "long"
                else 1 + self.slippage_rate
            )
            perp_exit = perpetual_reference_price * (
                1 - self.slippage_rate
                if position["perpetual_side"] == "long"
                else 1 + self.slippage_rate
            )
            spot_sign = 1 if position["spot_side"] == "long" else -1
            perp_sign = (
                1 if position["perpetual_side"] == "long" else -1
            )
            spot_pnl = (
                spot_exit - position["spot_entry_price"]
            ) * position["spot_quantity"] * spot_sign
            perp_pnl = (
                perp_exit - position["perpetual_entry_price"]
            ) * position["perpetual_quantity"] * perp_sign
            closing_fees = (
                position["spot_quantity"] * spot_exit * self.fee_rate
                + position["perpetual_quantity"] * perp_exit * self.fee_rate
            )
            elapsed_hours = (
                timestamp_ms - position["last_accounting_timestamp_ms"]
            ) / 3_600_000
            final_borrow_cost = 0.0
            if position["spot_side"] == "short":
                final_borrow_cost = (
                    position["spot_quantity"]
                    * spot_reference_price
                    * position["spot_borrow_rate_per_hour"]
                    * elapsed_hours
                )

            gross_pnl = spot_pnl + perp_pnl
            net_pnl = (
                gross_pnl
                + position["funding_income_usdt"]
                - position["opening_fees_usdt"]
                - closing_fees
                - position["borrow_cost_usdt"]
                - position.get("execution_adjustment_cost_usdt", 0.0)
                - final_borrow_cost
            )
            values = (
                spot_exit,
                perp_exit,
                spot_pnl,
                perp_pnl,
                closing_fees,
                final_borrow_cost,
                net_pnl,
            )
            if not all(math.isfinite(value) for value in values):
                return self._reject("平仓盈亏计算溢出")

            before = self._capture_mutable_state()
            # 结算时资金费及既往借币成本已经入账，余额只再扣除平仓
            # 价格损益、开仓手续费（此前已扣）、平仓手续费和最后一段借币成本。
            self.balance += gross_pnl - closing_fees - final_borrow_cost
            if not math.isfinite(self.balance):
                self._restore_mutable_state(before)
                return self._reject("平仓后账户权益溢出")
            self.bankrupt = self.balance < 0
            record = {
                **position,
                "closed_at_ms": timestamp_ms,
                "close_reason": reason.strip(),
                "close_event_id": close_event_id,
                "spot_exit_price": spot_exit,
                "perpetual_exit_price": perp_exit,
                "spot_gross_pnl_usdt": round(spot_pnl, 8),
                "perpetual_gross_pnl_usdt": round(perp_pnl, 8),
                "gross_pnl_usdt": round(gross_pnl, 8),
                "closing_fees_usdt": round(closing_fees, 8),
                "final_borrow_cost_usdt": round(final_borrow_cost, 8),
                "net_pnl_usdt": round(net_pnl, 8),
                "final_balance": round(self.balance, 8),
                "bankrupt": self.bankrupt,
                "funding_events": position["funding_events"],
                "mode": "paper_only",
            }
            self.history.append(record)
            self.position = None
            persistence_error = self._persist_mutation(before)
            if persistence_error is not None:
                return self._reject(f"模拟平仓持久化失败并已回滚：{persistence_error}")
            return {"status": "closed", **record}

    def get_state(self, *, spot_price=None, perpetual_price=None):
        """返回账户和当前仓位快照；可选计算未实现价差盈亏。"""
        with self._lock:
            state = {
                "mode": "paper_only",
                "initial_balance": self.initial_balance,
                "balance": round(self.balance, 8),
                "bankrupt": self.bankrupt,
                "closed_trades": len(self.history),
                "execution_event_count": len(self.execution_events),
                "persistence_enabled": self._state_store is not None,
                "state_version": self._state_version if self._state_store is not None else None,
                "has_open_position": self.position is not None,
                "position": None,
            }
            if self.position is None:
                return state

            position = dict(self.position)
            state["position"] = position
            if spot_price is not None or perpetual_price is not None:
                if not _positive(spot_price) or not _positive(perpetual_price):
                    state["mark_status"] = "unavailable"
                    return state
                spot_sign = 1 if position["spot_side"] == "long" else -1
                perp_sign = (
                    1 if position["perpetual_side"] == "long" else -1
                )
                spot_pnl = (
                    spot_price - position["spot_entry_price"]
                ) * position["spot_quantity"] * spot_sign
                perp_pnl = (
                    perpetual_price - position["perpetual_entry_price"]
                ) * position["perpetual_quantity"] * perp_sign
                unrealized = (
                    spot_pnl
                    + perp_pnl
                    + position["funding_income_usdt"]
                    - position["opening_fees_usdt"]
                    - position["borrow_cost_usdt"]
                    - position.get("execution_adjustment_cost_usdt", 0.0)
                )
                state["mark_status"] = "success"
                state["unrealized_net_pnl_usdt"] = round(unrealized, 8)
            return state
