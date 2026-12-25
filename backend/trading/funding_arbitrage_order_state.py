"""双腿资金费率套利模拟订单状态机。

只处理模拟订单事件，不提交真实订单、不调用交易所私有接口。
当两腿状态不再能形成完整对冲时，显式输出紧急修复要求。
"""
import copy
import math
import threading


LEG_STATES = {
    "NEW",
    "SUBMITTED",
    "PARTIALLY_FILLED",
    "FILLED",
    "CANCEL_PENDING",
    "CANCELLED",
    "REJECTED",
    "EXPIRED",
}

_TRANSITIONS = {
    "NEW": {"SUBMITTED", "REJECTED", "EXPIRED"},
    "SUBMITTED": {
        "PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING",
        "CANCELLED", "REJECTED", "EXPIRED",
    },
    "PARTIALLY_FILLED": {
        "PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING",
        "CANCELLED", "REJECTED", "EXPIRED",
    },
    "CANCEL_PENDING": {
        "PARTIALLY_FILLED", "FILLED", "CANCELLED", "REJECTED", "EXPIRED",
    },
    "FILLED": set(),
    "CANCELLED": set(),
    "REJECTED": set(),
    "EXPIRED": set(),
}


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, TypeError, ValueError):
        return False


def _positive(value):
    return _finite(value) and value > 0


class FundingArbitrageOrderStateMachine:
    """追踪现货腿和永续腿的模拟订单状态与成交数量。"""

    def __init__(
        self,
        *,
        symbol,
        spot_order_id,
        perpetual_order_id,
        spot_side,
        perpetual_side,
        spot_quantity,
        perpetual_quantity,
        created_at_ms,
        max_order_age_ms=10_000,
        state_store=None,
        order_key=None,
    ):
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("交易对无效")
        if not isinstance(spot_order_id, str) or not spot_order_id.strip():
            raise ValueError("现货模拟订单ID无效")
        if not isinstance(perpetual_order_id, str) or not perpetual_order_id.strip():
            raise ValueError("永续模拟订单ID无效")
        if spot_side not in ("BUY", "SELL") or perpetual_side not in ("BUY", "SELL"):
            raise ValueError("双腿订单方向无效")
        if spot_side == perpetual_side:
            raise ValueError("套利双腿订单方向必须相反")
        if not _positive(spot_quantity) or not _positive(perpetual_quantity):
            raise ValueError("双腿订单数量必须为有限正数")
        if (
            isinstance(created_at_ms, bool)
            or not isinstance(created_at_ms, int)
            or created_at_ms <= 0
        ):
            raise ValueError("订单创建时间戳无效")
        if (
            isinstance(max_order_age_ms, bool)
            or not isinstance(max_order_age_ms, int)
            or max_order_age_ms <= 0
        ):
            raise ValueError("订单最大有效时间无效")

        self.symbol = symbol.strip().upper()
        self.created_at_ms = created_at_ms
        self.max_order_age_ms = max_order_age_ms
        self.legs = {
            "spot": self._new_leg(
                spot_order_id.strip(), spot_side, float(spot_quantity)
            ),
            "perpetual": self._new_leg(
                perpetual_order_id.strip(), perpetual_side, float(perpetual_quantity)
            ),
        }
        self.events = []
        self._lock = threading.RLock()
        self._state_store = state_store
        self._order_key = order_key
        self._state_version = 0
        self.execution = {"status": "pending", "result": None}
        if (self._state_store is None) != (self._order_key is None):
            raise ValueError("持久化订单状态必须同时提供存储对象和订单标识")
        if self._state_store is not None:
            self._restore_or_initialize_persisted_state()


    def _config_snapshot(self):
        return {
            "symbol": self.symbol,
            "created_at_ms": self.created_at_ms,
            "max_order_age_ms": self.max_order_age_ms,
            "spot_order_id": self.legs["spot"]["order_id"],
            "spot_side": self.legs["spot"]["side"],
            "spot_quantity": self.legs["spot"]["quantity"],
            "perpetual_order_id": self.legs["perpetual"]["order_id"],
            "perpetual_side": self.legs["perpetual"]["side"],
            "perpetual_quantity": self.legs["perpetual"]["quantity"],
        }

    def _export_persisted_state(self):
        return {
            "schema_version": 1,
            "config": self._config_snapshot(),
            "legs": copy.deepcopy(self.legs),
            "events": copy.deepcopy(self.events),
            "aggregate_status": self._aggregate_status(),
            "execution": copy.deepcopy(self.execution),
        }

    def _restore_or_initialize_persisted_state(self):
        snapshot = self._state_store.load_order_state(self._order_key)
        if snapshot is None:
            self._state_version = self._state_store.save_order_state(
                self._order_key,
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
            raise ValueError("持久化模拟订单配置不匹配或版本不受支持")
        legs = payload.get("legs")
        events = payload.get("events")
        if not isinstance(legs, dict) or set(legs) != {"spot", "perpetual"}:
            raise ValueError("持久化模拟订单腿数据格式无效")
        for name, leg in legs.items():
            original = self.legs[name]
            if (
                not isinstance(leg, dict)
                or leg.get("order_id") != original["order_id"]
                or leg.get("side") != original["side"]
                or leg.get("quantity") != original["quantity"]
                or not isinstance(leg.get("status"), str)
                or leg.get("status") not in LEG_STATES
                or not _finite(leg.get("filled_quantity"))
                or not 0 <= leg["filled_quantity"] <= leg["quantity"]
                or (
                    leg.get("average_fill_price") is not None
                    and not _positive(leg.get("average_fill_price"))
                )
                or (
                    leg["filled_quantity"] > 0
                    and not _positive(leg.get("average_fill_price"))
                )
                or (
                    leg["filled_quantity"] == 0
                    and leg.get("average_fill_price") is not None
                )
                or (
                    leg.get("status") in {"NEW", "SUBMITTED"}
                    and leg["filled_quantity"] != 0
                )
                or (
                    leg.get("status") == "PARTIALLY_FILLED"
                    and not 0 < leg["filled_quantity"] < leg["quantity"]
                )
                or (
                    leg.get("status") == "FILLED"
                    and leg["filled_quantity"] != leg["quantity"]
                )
                or (
                    leg.get("last_received_at_ms") is not None
                    and (
                        isinstance(leg["last_received_at_ms"], bool)
                        or not isinstance(leg["last_received_at_ms"], int)
                        or leg["last_received_at_ms"] < self.created_at_ms
                        or (
                            leg.get("updated_at_ms") is not None
                            and (
                                isinstance(leg["updated_at_ms"], bool)
                                or not isinstance(leg["updated_at_ms"], int)
                                or leg["last_received_at_ms"] < leg["updated_at_ms"]
                            )
                        )
                    )
                )
                or (
                    leg.get("reason") is not None
                    and (
                        not isinstance(leg.get("reason"), str)
                        or not leg["reason"].strip()
                    )
                )
                or (
                    leg.get("updated_at_ms") is not None
                    and (
                        isinstance(leg["updated_at_ms"], bool)
                        or not isinstance(leg["updated_at_ms"], int)
                        or leg["updated_at_ms"] < self.created_at_ms
                    )
                )
            ):
                raise ValueError("持久化模拟订单腿字段校验失败")
        if not isinstance(events, list) or any(not isinstance(item, dict) for item in events):
            raise ValueError("持久化模拟订单事件列表无效")
        execution = payload.get(
            "execution", {"status": "pending", "result": None}
        )
        if (
            not isinstance(execution, dict)
            or execution.get("status") not in {"pending", "processing", "completed"}
            or (
                execution.get("status") == "completed"
                and not isinstance(execution.get("result"), dict)
            )
            or (
                execution.get("status") != "completed"
                and execution.get("result") is not None
            )
        ):
            raise ValueError("持久化模拟订单执行状态无效")
        self.legs = copy.deepcopy(legs)
        self.events = copy.deepcopy(events)
        self.execution = copy.deepcopy(execution)
        if payload.get("aggregate_status") != self._aggregate_status():
            raise ValueError("持久化模拟订单汇总状态不一致")
        self._state_version = snapshot["version"]

    @classmethod
    def restore_from_store(cls, state_store, order_key):
        snapshot = state_store.load_order_state(order_key)
        if snapshot is None:
            raise ValueError("找不到可恢复的模拟订单状态")
        config = snapshot["state"].get("config")
        if not isinstance(config, dict):
            raise ValueError("模拟订单恢复配置无效")
        return cls(
            symbol=config["symbol"],
            spot_order_id=config["spot_order_id"],
            perpetual_order_id=config["perpetual_order_id"],
            spot_side=config["spot_side"],
            perpetual_side=config["perpetual_side"],
            spot_quantity=config["spot_quantity"],
            perpetual_quantity=config["perpetual_quantity"],
            created_at_ms=config["created_at_ms"],
            max_order_age_ms=config["max_order_age_ms"],
            state_store=state_store,
            order_key=order_key,
        )

    def _persist_after_update(self, previous_legs, previous_events):
        if self._state_store is None:
            return None
        try:
            self._state_version = self._state_store.save_order_state(
                self._order_key,
                self._export_persisted_state(),
                expected_version=self._state_version,
            )
        except Exception as exc:
            self.legs = previous_legs
            self.events = previous_events
            return str(exc)
        return None

    def _persist_execution_change(self, previous_execution):
        if self._state_store is None:
            return None
        try:
            self._state_version = self._state_store.save_order_state(
                self._order_key,
                self._export_persisted_state(),
                expected_version=self._state_version,
            )
        except Exception as exc:
            self.execution = previous_execution
            return str(exc)
        return None

    def claim_execution(self):
        """以持久化CAS领取一次性终态结算权，防止重放重复记账。"""
        with self._lock:
            if self.execution["status"] == "completed":
                return {
                    "status": "completed",
                    "result": copy.deepcopy(self.execution["result"]),
                }
            if self.execution["status"] == "processing":
                return {"status": "in_progress"}
            previous = copy.deepcopy(self.execution)
            self.execution = {"status": "processing", "result": None}
            error = self._persist_execution_change(previous)
            if error is not None:
                return {"status": "rejected", "reason": f"执行领取持久化失败：{error}"}
            return {"status": "claimed"}

    def complete_execution(self, result):
        """持久化一次性执行结果；失败时保留processing以阻止危险重放。"""
        if not isinstance(result, dict):
            return {"status": "rejected", "reason": "执行结果必须为对象"}
        with self._lock:
            if self.execution["status"] != "processing":
                return {"status": "rejected", "reason": "当前订单没有待完成的执行领取"}
            previous = copy.deepcopy(self.execution)
            self.execution = {
                "status": "completed",
                "result": copy.deepcopy(result),
            }
            error = self._persist_execution_change(previous)
            if error is not None:
                return {"status": "rejected", "reason": f"执行结果持久化失败：{error}"}
            return {"status": "completed"}

    def complete_execution_with_account(
        self,
        account_store,
        account_key,
        account_state,
        *,
        expected_account_version,
        result,
    ):
        """将账户快照与订单完成结果作为一个SQLite事务提交。"""
        if not isinstance(result, dict):
            return {"status": "rejected", "reason": "执行结果必须为对象"}
        if self._state_store is not account_store or self._order_key is None:
            return {"status": "rejected", "reason": "账户与订单必须共享同一持久化存储"}
        with self._lock:
            if self.execution["status"] != "processing":
                return {"status": "rejected", "reason": "当前订单没有待完成的执行领取"}
            previous = copy.deepcopy(self.execution)
            self.execution = {
                "status": "completed",
                "result": copy.deepcopy(result),
            }
            try:
                account_version, order_version = account_store.save_account_and_order_state(
                    account_key,
                    account_state,
                    expected_account_version=expected_account_version,
                    order_key=self._order_key,
                    order_state=self._export_persisted_state(),
                    expected_order_version=self._state_version,
                )
            except Exception as exc:
                self.execution = previous
                return {"status": "rejected", "reason": f"账户与订单原子提交失败：{exc}"}
            self._state_version = order_version
            return {
                "status": "completed",
                "account_version": account_version,
                "order_version": order_version,
            }

    def get_execution_recovery_status(self):
        """只读检查终态执行的恢复安全状态；绝不自动重置processing领取。"""
        with self._lock:
            execution_status = self.execution["status"]
            filled_quantities = {
                name: leg["filled_quantity"]
                for name, leg in self.legs.items()
            }
            has_fills = any(quantity > 0 for quantity in filled_quantities.values())
            if execution_status == "completed":
                recovery_action = "replay_cached_result"
                automatic_replay_allowed = True
            elif execution_status == "processing":
                recovery_action = "manual_reconciliation_required"
                automatic_replay_allowed = False
            else:
                recovery_action = "safe_to_claim_if_terminal"
                automatic_replay_allowed = True
            return {
                "execution_status": execution_status,
                "aggregate_order_status": self._aggregate_status(),
                "has_fills": has_fills,
                "filled_quantities": filled_quantities,
                "event_count": len(self.events),
                "durable": self._state_store is not None,
                "order_key": self._order_key,
                "state_version": self._state_version,
                "recovery_action": recovery_action,
                "automatic_replay_allowed": automatic_replay_allowed,
                "mode": "paper_only",
            }

    @staticmethod
    def _new_leg(order_id, side, quantity):
        return {
            "order_id": order_id,
            "side": side,
            "quantity": quantity,
            "filled_quantity": 0.0,
            "average_fill_price": None,
            "status": "NEW",
            "updated_at_ms": None,
            "last_received_at_ms": None,
            "reason": None,
        }

    def _aggregate_status(self):
        statuses = [leg["status"] for leg in self.legs.values()]
        fills = [leg["filled_quantity"] for leg in self.legs.values()]
        if all(status == "FILLED" for status in statuses):
            return "HEDGED_FILLED"
        terminal_statuses = {"CANCELLED", "REJECTED", "EXPIRED"}
        if any(status in terminal_statuses for status in statuses):
            if any(quantity > 0 for quantity in fills):
                return "EMERGENCY_UNWIND_REQUIRED"
            active_statuses = {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}
            if any(status in active_statuses for status in statuses):
                return "CANCEL_OTHER_LEG_REQUIRED"
            if all(status in terminal_statuses or status == "NEW" for status in statuses):
                return "CLOSED_NO_FILL"
        if any(
            status in {"CANCELLED", "REJECTED", "EXPIRED"}
            for status in statuses
        ):
            return "CANCEL_OTHER_LEG_REQUIRED"
        if "FILLED" in statuses:
            return "HEDGE_INCOMPLETE"
        if any(status == "PARTIALLY_FILLED" for status in statuses):
            return "PARTIALLY_FILLED"
        if any(status == "CANCEL_PENDING" for status in statuses):
            return "CANCEL_PENDING"
        if all(status == "NEW" for status in statuses):
            return "NEW"
        return "SUBMITTED"

    def apply_update(
        self,
        leg,
        *,
        status,
        filled_quantity,
        average_fill_price,
        timestamp_ms,
        reason=None,
    ):
        """应用一条模拟交易所回报；成交数量只能单调增加。"""
        with self._lock:
            if not isinstance(leg, str) or leg not in self.legs:
                return {"status": "rejected", "reason": "未知套利腿"}
            if not isinstance(status, str) or status not in LEG_STATES or status == "NEW":
                return {"status": "rejected", "reason": "订单状态无效"}
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms < self.created_at_ms
            ):
                return {"status": "rejected", "reason": "订单事件时间戳无效"}
            order_age_ms = timestamp_ms - self.created_at_ms
            if status == "EXPIRED" and order_age_ms <= self.max_order_age_ms:
                return {"status": "rejected", "reason": "订单尚未超过最大有效时间，不能标记超时"}
            if order_age_ms > self.max_order_age_ms:
                if status not in {"EXPIRED", "CANCELLED"}:
                    return {"status": "rejected", "reason": "订单事件超过最大有效时间"}
            if reason is not None and (
                not isinstance(reason, str) or not reason.strip()
            ):
                return {"status": "rejected", "reason": "订单事件原因无效"}

            current = self.legs[leg]
            if current["updated_at_ms"] is not None and timestamp_ms <= current["updated_at_ms"]:
                return {"status": "rejected", "reason": "订单事件时间重复或倒退"}
            if status not in _TRANSITIONS[current["status"]]:
                return {"status": "rejected", "reason": "订单状态转换不允许"}
            if not _finite(filled_quantity) or filled_quantity < current["filled_quantity"]:
                return {"status": "rejected", "reason": "累计成交数量无效或发生倒退"}
            if filled_quantity > current["quantity"]:
                return {"status": "rejected", "reason": "累计成交数量超过委托数量"}
            if status == "SUBMITTED" and filled_quantity != 0:
                return {"status": "rejected", "reason": "刚提交订单不能已有成交数量"}
            if status == "PARTIALLY_FILLED" and not 0 < filled_quantity < current["quantity"]:
                return {"status": "rejected", "reason": "部分成交数量必须大于零且小于委托数量"}
            if status == "FILLED" and filled_quantity != current["quantity"]:
                return {"status": "rejected", "reason": "完全成交数量必须等于委托数量"}
            if status in {"CANCELLED", "REJECTED", "EXPIRED"} and filled_quantity > 0:
                if not _positive(average_fill_price):
                    return {"status": "rejected", "reason": "已有成交的终态订单必须提供有效均价"}
            if filled_quantity > 0 and not _positive(average_fill_price):
                return {"status": "rejected", "reason": "累计成交数量大于零时必须提供有效均价"}
            if filled_quantity == 0 and average_fill_price is not None:
                return {"status": "rejected", "reason": "零成交订单不能提供成交均价"}

            previous_legs = copy.deepcopy(self.legs)
            previous_events = copy.deepcopy(self.events)
            current.update({
                "status": status,
                "filled_quantity": float(filled_quantity),
                "average_fill_price": (
                    float(average_fill_price) if average_fill_price is not None else None
                ),
                "updated_at_ms": timestamp_ms,
                "last_received_at_ms": max(
                    current.get("last_received_at_ms") or timestamp_ms,
                    timestamp_ms,
                ),
                "reason": reason.strip() if isinstance(reason, str) else None,
            })
            event = {
                "leg": leg,
                "order_id": current["order_id"],
                "order_status": status,
                "filled_quantity": current["filled_quantity"],
                "average_fill_price": current["average_fill_price"],
                "timestamp_ms": timestamp_ms,
                "aggregate_status": self._aggregate_status(),
            }
            self.events.append(event)
            persistence_error = self._persist_after_update(
                previous_legs, previous_events
            )
            if persistence_error is not None:
                return {
                    "status": "rejected",
                    "reason": f"订单状态持久化失败并已回滚：{persistence_error}",
                }
            return {"status": "accepted", **event}

    def reconcile_late_fill(
        self,
        leg,
        *,
        filled_quantity,
        average_fill_price,
        exchange_timestamp_ms,
        received_at_ms,
        reason="late_fill_reconciled_after_cancel_event",
    ):
        """接纳发生于撤单请求/确认之前、但本地乱序收到的累计成交回报。

        这不是对撤单之后新成交的放行；交易所事件时间必须不晚于当前撤单状态事件。
        """
        with self._lock:
            if not isinstance(leg, str) or leg not in self.legs:
                return {"status": "rejected", "reason": "未知套利腿"}
            current = self.legs[leg]
            if current["status"] not in {"CANCEL_PENDING", "CANCELLED"}:
                return {"status": "rejected", "reason": "迟到成交对账仅适用于撤单请求中或已确认撤单的订单腿"}
            cancel_ack_timestamp = current.get("updated_at_ms")
            if (
                isinstance(cancel_ack_timestamp, bool)
                or not isinstance(cancel_ack_timestamp, int)
                or cancel_ack_timestamp < self.created_at_ms
                or isinstance(exchange_timestamp_ms, bool)
                or not isinstance(exchange_timestamp_ms, int)
                or exchange_timestamp_ms < self.created_at_ms
                or exchange_timestamp_ms > cancel_ack_timestamp
            ):
                return {"status": "rejected", "reason": "迟到成交的交易所时间必须位于当前撤单状态事件之前"}
            last_received = current.get("last_received_at_ms")
            if last_received is None:
                last_received = cancel_ack_timestamp
            if (
                isinstance(received_at_ms, bool)
                or not isinstance(received_at_ms, int)
                or received_at_ms <= last_received
                or received_at_ms < cancel_ack_timestamp
                or received_at_ms <= exchange_timestamp_ms
            ):
                return {"status": "rejected", "reason": "迟到成交接收时间无效或发生倒退"}
            if self.execution["status"] == "processing":
                return {
                    "status": "deferred",
                    "reason": "订单结算正在执行；必须在结算结束后重试迟到成交对账",
                }
            if (
                not _finite(filled_quantity)
                or filled_quantity <= current["filled_quantity"]
                or filled_quantity > current["quantity"]
            ):
                return {"status": "rejected", "reason": "迟到成交累计数量必须单调增加且不超过委托数量"}
            if not _positive(average_fill_price):
                return {"status": "rejected", "reason": "迟到成交累计均价无效"}
            if not isinstance(reason, str) or not reason.strip():
                return {"status": "rejected", "reason": "迟到成交对账原因无效"}

            previous_legs = copy.deepcopy(self.legs)
            previous_events = copy.deepcopy(self.events)
            previous_execution = copy.deepcopy(self.execution)
            next_status = (
                "FILLED"
                if filled_quantity == current["quantity"]
                else current["status"]
            )
            current.update({
                "status": next_status,
                "filled_quantity": float(filled_quantity),
                "average_fill_price": float(average_fill_price),
                "last_received_at_ms": received_at_ms,
            })
            superseded_execution = None
            if self.execution["status"] == "completed":
                superseded_execution = copy.deepcopy(self.execution)
                self.execution = {"status": "pending", "result": None}
            event = {
                "event_type": "late_fill_reconciliation",
                "leg": leg,
                "order_id": current["order_id"],
                "order_status": next_status,
                "filled_quantity": current["filled_quantity"],
                "average_fill_price": current["average_fill_price"],
                "exchange_timestamp_ms": exchange_timestamp_ms,
                "timestamp_ms": received_at_ms,
                "reason": reason.strip(),
                "superseded_execution": superseded_execution,
                "aggregate_status": self._aggregate_status(),
            }
            self.events.append(event)
            persistence_error = self._persist_after_update(
                previous_legs, previous_events
            )
            if persistence_error is not None:
                self.execution = previous_execution
                return {
                    "status": "rejected",
                    "reason": f"迟到成交对账持久化失败并已回滚：{persistence_error}",
                }
            return {"status": "accepted", **event}

    def expire_overdue(self, *, timestamp_ms):
        """将超时且仍未终结的订单腿标记为 EXPIRED。"""
        with self._lock:
            if (
                isinstance(timestamp_ms, bool)
                or not isinstance(timestamp_ms, int)
                or timestamp_ms <= 0
            ):
                return {"status": "rejected", "reason": "超时检查时间戳无效"}
            expired = []
            for leg_name, leg in self.legs.items():
                if (
                    leg["status"] in {"NEW", "SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}
                    and timestamp_ms - self.created_at_ms > self.max_order_age_ms
                ):
                    result = self.apply_update(
                        leg_name,
                        status="EXPIRED",
                        filled_quantity=leg["filled_quantity"],
                        average_fill_price=leg["average_fill_price"],
                        timestamp_ms=timestamp_ms,
                        reason="simulated_order_timeout",
                    )
                    if result.get("status") == "accepted":
                        expired.append(leg_name)
            return {
                "status": "expired" if expired else "no_change",
                "expired_legs": expired,
                "aggregate_status": self._aggregate_status(),
            }

    def get_state(self):
        with self._lock:
            return {
                "mode": "paper_only",
                "symbol": self.symbol,
                "created_at_ms": self.created_at_ms,
                "aggregate_status": self._aggregate_status(),
                "legs": {name: dict(value) for name, value in self.legs.items()},
                "event_count": len(self.events),
                "events": [dict(event) for event in self.events],
                "persistence_enabled": self._state_store is not None,
                "state_version": self._state_version if self._state_store is not None else None,
                "execution": copy.deepcopy(self.execution),
                "warning": "该状态机仅验证模拟订单事件，不代表真实交易所订单状态。",
            }
