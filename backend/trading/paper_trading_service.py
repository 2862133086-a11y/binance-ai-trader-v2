"""币安公开行情到模拟账户的服务编排层。

只读取公开行情并调用 TradingEngine/PaperTrader，
不会连接真实账户或发送真实订单。
"""

import math
from decimal import Decimal, InvalidOperation
import os
import threading
import time
import uuid

from backend.trading.paper_order_state import PaperOrderStateStore, PaperTradingPausedError
from backend.market_data.data_validator import validate_market_data
from backend.market_data.binance_websocket import BinanceFuturesWebSocket
from backend.market_data.binance_futures import (
    get_futures_order_book,
    get_futures_price,
    get_verified_futures_contract_metadata,
)
from backend.market_data.kline_provider import BinanceKlineProvider
from backend.market_data.market_data_monitor import MarketDataMonitor
from backend.market_data.kline_integrity_checker import INTERVAL_MS
from backend.market_data.price_anomaly import is_price_jump
from backend.market_data.cross_source_monitor import CrossSourcePriceGuard
from backend.trading.paper_trader import PaperTrader
from backend.risk.market_event_filter import MarketEventRiskFilter
from backend.risk.market_stress_guard import MarketStressGuard
from backend.trading.trading_engine import TradingEngine


def _parse_bool_env(name, default=False):
    """严格解析布尔环境变量；未知值拒绝启动，避免安全开关静默失效。"""
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"{name} 必须是明确的 true/false 布尔值")


def _timestamp_ms(value):
    """将秒/毫秒时间戳统一为毫秒；无效值返回None。"""
    if isinstance(value, bool):
        return None

    try:
        timestamp = float(value)
    except (TypeError, ValueError, OverflowError):
        return None

    if not math.isfinite(timestamp) or timestamp < 0:
        return None

    if timestamp <= 100_000_000_000:
        timestamp *= 1000

    return timestamp if math.isfinite(timestamp) else None


def _valid_positive_finite_number(value):
    """成交输入只接受有限、严格为正的数值，拒绝bool和字符串隐式转换。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value)) and value > 0
    except (TypeError, ValueError, OverflowError):
        return False


def _valid_nonnegative_timestamp(value):
    """成交事件时间只接受有限、非负的数值。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value)) and value >= 0
    except (TypeError, ValueError, OverflowError):
        return False


def _decimal_evidence_value(value, field, *, positive=False):
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field}无效")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field}无效") from None
    if not number.is_finite() or (number <= 0 if positive else number < 0):
        raise ValueError(f"{field}必须是有限的{'正数' if positive else '非负数'}")
    return number


def _canonical_decimal(value):
    rendered = format(value.normalize(), "f")
    return rendered if rendered not in {"-0", ""} else "0"


def _build_open_v2_notional_evidence(
    symbol, quantity, decision_context, contract_metadata_source,
    *, max_book_age_ms,
):
    """Build immutable OPEN notional fields only from verified decision-time inputs."""
    if not isinstance(symbol, str) or not symbol or symbol != symbol.upper():
        raise ValueError("OPEN v2交易对无效")
    if not callable(contract_metadata_source):
        raise ValueError("可信合约元数据来源不可用")
    if not isinstance(decision_context, dict):
        raise ValueError("OPEN v2决策上下文缺失")

    required_text = ("market_regime", "market_regime_version")
    for field in required_text:
        value = decision_context.get(field)
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 80:
            raise ValueError(f"OPEN v2决策上下文字段{field}无效")
    if len(
        f"{decision_context['market_regime'].strip()}@"
        f"{decision_context['market_regime_version'].strip()}"
    ) > 80:
        raise ValueError("OPEN v2校准分组键过长")
    context_version = decision_context.get("decision_context_version")
    if (
        decision_context.get("decision_timestamp_unit") != "s"
        or decision_context.get("orderbook_snapshot_timestamp_unit") != "ms"
        or isinstance(context_version, bool)
        or not isinstance(context_version, int)
        or context_version != 1
    ):
        raise ValueError("OPEN v2决策上下文版本或时间单位无效")

    decision_seconds = _decimal_evidence_value(
        decision_context.get("decision_timestamp"), "decision_timestamp", positive=True
    )
    decision_ms_decimal = decision_seconds * Decimal(1000)
    if decision_ms_decimal != decision_ms_decimal.to_integral_value():
        raise ValueError("OPEN v2决策时间戳必须精确到毫秒")
    decision_ms = int(decision_ms_decimal)
    if decision_ms > 4_102_444_800_000:
        raise ValueError("OPEN v2决策时间戳超出范围")

    arrival_mid = _decimal_evidence_value(
        decision_context.get("arrival_mid_price"), "arrival_mid_price", positive=True
    )
    orderbook_timestamp = decision_context.get("orderbook_snapshot_timestamp")
    book_age = decision_context.get("orderbook_snapshot_age_ms")
    if (
        isinstance(orderbook_timestamp, bool)
        or not isinstance(orderbook_timestamp, int)
        or orderbook_timestamp <= 0
        or orderbook_timestamp > 4_102_444_800_000
        or isinstance(book_age, bool)
        or not isinstance(book_age, int)
        or book_age < 0
        or book_age > max_book_age_ms
    ):
        raise ValueError("OPEN v2订单簿快照时间或新鲜度无效")
    expected_age = max(0, decision_ms - orderbook_timestamp)
    if abs(expected_age - book_age) > 2:
        raise ValueError("OPEN v2订单簿快照年龄与时间戳不一致")

    _decimal_evidence_value(decision_context.get("spread_bps"), "spread_bps")
    _decimal_evidence_value(decision_context.get("bid_depth_usdt"), "bid_depth_usdt")
    _decimal_evidence_value(decision_context.get("ask_depth_usdt"), "ask_depth_usdt")
    order_quantity = _decimal_evidence_value(quantity, "order_quantity", positive=True)
    target_notional = order_quantity * arrival_mid
    if not target_notional.is_finite() or target_notional <= 0:
        raise ValueError("OPEN v2目标名义金额计算无效")

    metadata_result = contract_metadata_source(symbol)
    if (
        not isinstance(metadata_result, dict)
        or metadata_result.get("status") != "success"
        or metadata_result.get("symbol") != symbol
        or not isinstance(metadata_result.get("data"), list)
        or len(metadata_result["data"]) != 1
    ):
        raise ValueError("无法取得唯一、可信的Binance合约元数据")
    metadata = metadata_result["data"][0]
    if (
        not isinstance(metadata, dict)
        or metadata.get("source") != "binance_live_exchange_info_verified"
        or metadata.get("symbol") != symbol
        or metadata.get("status") != "TRADING"
        or metadata.get("contractType") != "PERPETUAL"
        or metadata.get("quoteAsset") != "USDT"
        or not symbol.endswith("USDT")
        or isinstance(metadata.get("verified_at_ms"), bool)
        or not isinstance(metadata.get("verified_at_ms"), int)
        or metadata.get("verified_at_ms") <= 0
    ):
        raise ValueError("Binance合约元数据不符合当前证据schema的USDT永续要求")

    return {
        "intent_schema_version": 2,
        "target_notional_quote": _canonical_decimal(target_notional),
        "notional_quote_asset": metadata["quoteAsset"],
        "notional_reference_price": _canonical_decimal(arrival_mid),
        "notional_reference_price_kind": "arrival_mid",
        "notional_reference_timestamp_ms": decision_ms,
        "notional_calculation_version": 1,
    }



class PaperTradingService:
    """执行一次行情扫描、策略分析和可选模拟开仓。"""

    def __init__(
        self,
        kline_provider=None,
        trading_engine=None,
        price_source=None,
        order_book_source=None,
        depth_websocket=None,
        max_depth_book_age_ms=5000,
        market_data_monitor=None,
        max_price_jump_pct=0.05,
        max_altcoin_price_jump_pct=0.03,
        order_state_store=None,
        account_key=None,
        require_account_lease=None,
        account_lease_ttl_seconds=60.0,
        account_lease_acquire_timeout_seconds=0.0,
        confirmation_intervals=None,
        market_event_filter=None,
        spot_price_source=None,
        cross_source_price_guard=None,
        market_stress_guard=None,
        unified_portfolio_ledger=None,
        contract_metadata_source=None,
    ):
        if (
            market_event_filter is not None
            and not isinstance(market_event_filter, MarketEventRiskFilter)
        ):
            raise ValueError("market_event_filter 必须是 MarketEventRiskFilter 实例")
        self.market_event_filter = market_event_filter
        if spot_price_source is not None and not callable(spot_price_source):
            raise ValueError("spot_price_source 必须可调用")
        if (
            cross_source_price_guard is not None
            and not isinstance(cross_source_price_guard, CrossSourcePriceGuard)
        ):
            raise ValueError("cross_source_price_guard 类型无效")
        if cross_source_price_guard is not None and spot_price_source is None:
            raise ValueError("配置跨源价格守卫时必须提供 spot_price_source")
        self.spot_price_source = spot_price_source
        self.cross_source_price_guard = (
            cross_source_price_guard
            if cross_source_price_guard is not None
            else (
                CrossSourcePriceGuard()
                if spot_price_source is not None
                else None
            )
        )
        if market_stress_guard is not None and not isinstance(
            market_stress_guard, MarketStressGuard,
        ):
            raise ValueError("market_stress_guard必须是MarketStressGuard实例")
        self.market_stress_guard = (
            market_stress_guard
            if market_stress_guard is not None
            else MarketStressGuard()
        )
        self.kline_provider = (
            kline_provider
            if kline_provider is not None
            else BinanceKlineProvider()
        )
        if confirmation_intervals is None:
            confirmation_intervals = ()
        if (
            not isinstance(confirmation_intervals, (tuple, list))
            or len(set(confirmation_intervals)) != len(confirmation_intervals)
        ):
            raise ValueError("confirmation_intervals必须是唯一周期序列")
        base_intervals = {**INTERVAL_MS, "3d": 259_200_000, "1w": 604_800_000}
        self.confirmation_intervals = tuple(confirmation_intervals)
        for confirmation_interval in self.confirmation_intervals:
            if (
                not isinstance(confirmation_interval, str)
                or confirmation_interval not in base_intervals
            ):
                raise ValueError("确认周期不受支持")
        self._confirmation_interval_ms = base_intervals
        self.order_state_store = (
            order_state_store
            if order_state_store is not None
            else PaperOrderStateStore(
                os.getenv("PAPER_ORDER_DB_PATH", "data/paper_orders.sqlite3")
            )
        )
        if not isinstance(self.order_state_store, PaperOrderStateStore):
            raise ValueError("order_state_store 必须是 PaperOrderStateStore 实例")
        if unified_portfolio_ledger is not None and not all(
            callable(getattr(unified_portfolio_ledger, method, None))
            for method in ("audit_integrity", "audit_paper_references")
        ):
            raise ValueError("unified_portfolio_ledger必须提供只读完整性和引用审计")
        self.unified_portfolio_ledger = unified_portfolio_ledger

        # 默认服务必须让账户快照与订单状态共用同一 SQLite store，
        # 否则开仓账户状态和订单 FILLED 事件无法在同一事务提交。
        self.account_key = (
            account_key
            if account_key is not None
            else os.getenv("PAPER_ACCOUNT_KEY", "paper-main")
        )
        if (
            not isinstance(self.account_key, str)
            or not self.account_key.strip()
            or len(self.account_key.strip()) > 128
        ):
            raise ValueError("account_key 无效")
        self.account_key = self.account_key.strip()
        if require_account_lease is None:
            require_account_lease = _parse_bool_env(
                "PAPER_REQUIRE_ACCOUNT_LEASE", default=False,
            )
        if not isinstance(require_account_lease, bool):
            raise ValueError("require_account_lease必须是布尔值")
        if (
            isinstance(account_lease_ttl_seconds, bool)
            or not isinstance(account_lease_ttl_seconds, (int, float))
            or not math.isfinite(float(account_lease_ttl_seconds))
            or not 5 <= float(account_lease_ttl_seconds) <= 3600
        ):
            raise ValueError("account_lease_ttl_seconds必须在5到3600秒之间")
        if (
            isinstance(account_lease_acquire_timeout_seconds, bool)
            or not isinstance(account_lease_acquire_timeout_seconds, (int, float))
            or not math.isfinite(float(account_lease_acquire_timeout_seconds))
            or not 0 <= float(account_lease_acquire_timeout_seconds) <= 3600
        ):
            raise ValueError("account_lease_acquire_timeout_seconds必须在0到3600秒之间")
        self.require_account_lease = require_account_lease
        self.account_lease_ttl_seconds = float(account_lease_ttl_seconds)
        self.account_lease_acquire_timeout_seconds = float(
            account_lease_acquire_timeout_seconds
        )
        self.account_lease_owner_id = uuid.uuid4().hex
        self._account_lease_acquired = True
        if self.require_account_lease:
            # A crashed predecessor may leave a valid lease until its TTL expires.
            # Retry only for this bounded startup window; never steal an unexpired
            # lease, and leave all write paths fenced if another owner stays active.
            deadline = time.monotonic() + self.account_lease_acquire_timeout_seconds
            while True:
                self._account_lease_acquired = self.order_state_store.acquire_account_lease(
                    self.account_key,
                    self.account_lease_owner_id,
                    ttl_seconds=self.account_lease_ttl_seconds,
                )
                if self._account_lease_acquired:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(1.0, remaining))

        if trading_engine is None:
            self.trading_engine = TradingEngine(
                paper_trader=PaperTrader(
                    state_store=self.order_state_store,
                    account_key=self.account_key,
                    account_lease_owner_id=(
                        self.account_lease_owner_id
                        if self.require_account_lease and self._account_lease_acquired
                        else None
                    ),
                ),
                market_event_filter=market_event_filter,
            )
        else:
            self.trading_engine = trading_engine
            existing_event_filter = getattr(
                trading_engine, "market_event_filter", None,
            )
            if (
                market_event_filter is not None
                and existing_event_filter is not None
                and existing_event_filter is not market_event_filter
            ):
                raise ValueError(
                    "注入的TradingEngine与PaperTradingService必须共享同一市场事件过滤器"
                )
            if market_event_filter is not None:
                trading_engine.market_event_filter = market_event_filter
            elif existing_event_filter is not None:
                if not isinstance(existing_event_filter, MarketEventRiskFilter):
                    raise ValueError("注入的TradingEngine市场事件过滤器类型无效")
                self.market_event_filter = existing_event_filter
            injected_trader = getattr(trading_engine, "paper_trader", None)
            injected_store = getattr(injected_trader, "state_store", None)
            if injected_store is not None and injected_store is not self.order_state_store:
                raise ValueError(
                    "注入的 PaperTrader 与 PaperTradingService 必须共享同一个 state_store 实例"
                )
            if (
                injected_store is self.order_state_store
                and getattr(injected_trader, "account_key", self.account_key) != self.account_key
            ):
                raise ValueError("注入的PaperTrader与PaperTradingService必须使用相同account_key")
            if self.require_account_lease and injected_store is not self.order_state_store:
                raise ValueError("启用账户租约时，注入的PaperTrader必须共享同一SQLite存储")
            if self.require_account_lease and self._account_lease_acquired:
                injected_trader.account_lease_owner_id = self.account_lease_owner_id

        self.price_source = (
            price_source
            if price_source is not None
            else get_futures_price
        )
        self.order_book_source = (
            order_book_source
            if order_book_source is not None
            else get_futures_order_book
        )
        if contract_metadata_source is not None and not callable(contract_metadata_source):
            raise ValueError("contract_metadata_source必须可调用")
        self.contract_metadata_source = (
            contract_metadata_source
            if contract_metadata_source is not None
            else get_verified_futures_contract_metadata
        )
        if depth_websocket is not None and not callable(getattr(depth_websocket, "get_book", None)):
            raise ValueError("depth_websocket 必须提供 get_book(symbol, max_age_ms=...) 方法")
        if (
            isinstance(max_depth_book_age_ms, bool)
            or not isinstance(max_depth_book_age_ms, int)
            or not 100 <= max_depth_book_age_ms <= 60_000
        ):
            raise ValueError("max_depth_book_age_ms 必须是 100 到 60000 毫秒之间的整数")
        self.depth_websocket = depth_websocket
        self.max_depth_book_age_ms = max_depth_book_age_ms

        self.market_data_monitor = (
            market_data_monitor
            if market_data_monitor is not None
            else MarketDataMonitor()
        )
        self.max_price_jump_pct = max_price_jump_pct
        self._position_guard_stop = threading.Event()
        self._position_guard_lock = threading.Lock()
        self._position_guard_thread = None
        self._position_guard_last_result = None
        self._position_guard_closed = False
        self.max_altcoin_price_jump_pct = (
            max_altcoin_price_jump_pct
        )

        for threshold in (
            self.max_price_jump_pct,
            self.max_altcoin_price_jump_pct,
        ):
            if (
                isinstance(threshold, bool)
                or not isinstance(threshold, (int, float))
                or not 0 < threshold < 1
            ):
                raise ValueError("价格异动阈值必须在0和1之间")

        if (
            self.max_altcoin_price_jump_pct
            > self.max_price_jump_pct
        ):
            raise ValueError("山寨币价格异动阈值不能宽于普通币")

        if not isinstance(
            self.market_data_monitor,
            MarketDataMonitor,
        ):
            raise ValueError(
                "market_data_monitor 必须是 MarketDataMonitor 实例"
            )

        if not isinstance(
            self.kline_provider,
            BinanceKlineProvider,
        ):
            raise ValueError(
                "kline_provider 必须是 BinanceKlineProvider 实例"
            )

        if not isinstance(self.trading_engine, TradingEngine):
            raise ValueError(
                "trading_engine 必须是 TradingEngine 实例"
            )

        if not callable(self.price_source):
            raise ValueError("price_source 必须可调用")

        if not callable(self.order_book_source):
            raise ValueError("order_book_source 必须可调用")

        # 长时间空闲的服务也必须续租，避免租约自然过期后被第二个
        # worker 接管；写事务仍会独立执行 SQLite fencing 校验。
        self._lease_lock = threading.RLock()
        self._lease_heartbeat_stop = threading.Event()
        self._lease_heartbeat_thread = None
        if self.require_account_lease and self._account_lease_acquired:
            self._lease_heartbeat_thread = threading.Thread(
                target=self._account_lease_heartbeat_loop,
                name=f"paper-lease-{self.account_key}",
                daemon=True,
            )
            self._lease_heartbeat_thread.start()

    def _account_lease_heartbeat_loop(self):
        """在服务空闲期间定期续租；失败后永久fail closed。"""
        interval = max(1.0, min(self.account_lease_ttl_seconds / 3.0, 30.0))
        while not self._lease_heartbeat_stop.wait(interval):
            # 心跳、前台续租与close必须串行化。否则close可能在心跳仍执行
            # renew时释放租约，或在释放后被迟到的心跳再次续租。
            with self._lease_lock:
                if not self._account_lease_acquired:
                    return
                try:
                    renewed = self.order_state_store.renew_account_lease(
                        self.account_key,
                        self.account_lease_owner_id,
                        ttl_seconds=self.account_lease_ttl_seconds,
                    )
                except Exception:
                    renewed = False
                if not renewed:
                    self._account_lease_acquired = False
                    return

    def _account_lease_guard(self):
        """每次账户写操作前续租；租约过期或被接管后fail closed。"""
        if not self.require_account_lease:
            return None
        with self._lease_lock:
            if not self._account_lease_acquired:
                return {
                    "status": "reconciliation_required",
                    "reason": "当前模拟账户租约未获取，禁止写入",
                    "account_key": self.account_key,
                }
            try:
                renewed = self.order_state_store.renew_account_lease(
                    self.account_key,
                    self.account_lease_owner_id,
                    ttl_seconds=self.account_lease_ttl_seconds,
                )
            except Exception as error:
                # 存储暂时不可用也必须fail closed；不能让数据库异常穿透账户写入口。
                renewed = False
                detail = f"租约续租失败（{type(error).__name__}）"
            else:
                detail = "租约已过期或已被其他服务实例接管"
            if not renewed:
                self._account_lease_acquired = False
                return {
                    "status": "reconciliation_required",
                    "reason": f"模拟账户租约丢失，拒绝继续写入：{detail}",
                    "account_key": self.account_key,
                }
            return None

    def get_execution_readiness(self):
        """开仓前只读检查持久化快照、worker版本和未决订单；异常时fail closed。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            # 纯内存研究实例可保持兼容；一旦配置统一账本，就必须具备
            # 可交叉核验的持久化账户/订单存储，否则不允许走开仓路径。
            if self.unified_portfolio_ledger is not None:
                return {
                    "status": "reconciliation_required",
                    "reason": "统一账本对账要求PaperTrader与订单状态共用持久化存储",
                    "account_key": self.account_key,
                }
            return {
                "status": "ready",
                "mode": "paper_only",
                "persistence": "memory_only",
                "warning": "当前实例未启用持久化账户快照与订单账本",
            }
        try:
            snapshot = self.order_state_store.load_account_snapshot(self.account_key)
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"持久化账户快照不可读取：{type(error).__name__}",
                "account_key": self.account_key,
            }
        if (
            not isinstance(snapshot, dict)
            or isinstance(snapshot.get("version"), bool)
            or not isinstance(snapshot.get("version"), int)
            or snapshot["version"] < 1
            or not isinstance(snapshot.get("state"), dict)
        ):
            return {
                "status": "reconciliation_required",
                "reason": "持久化账户快照缺失或格式无效，禁止新开仓",
                "account_key": self.account_key,
            }
        # load_account_snapshot负责JSON/哈希层校验；这里再用当前账户配置
        # 做一次PaperTrader语义校验，防止运行期间出现结构正确但字段无效的快照。
        try:
            validator = PaperTrader(
                initial_balance=trader.initial_balance,
                fee_rate=trader.fee_rate,
                slippage_rate=trader.slippage_rate,
                max_daily_loss_percent=trader.max_daily_loss_percent,
                max_consecutive_losses=trader.max_consecutive_losses,
                allow_short=trader.allow_short,
                cooldown_seconds=trader.cooldown_seconds,
            )
            validator._load_state(payload=snapshot["state"])
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"持久化账户快照语义校验失败：{type(error).__name__}",
                "account_key": self.account_key,
            }
        try:
            active_orders = self.order_state_store.list_orders(
                active_only=True, account_key=self.account_key,
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"未终结订单账本不可读取：{type(error).__name__}",
                "account_key": self.account_key,
            }
        if active_orders:
            return {
                "status": "reconciliation_required",
                "reason": "存在未终结订单，必须先完成订单恢复核对，禁止新开仓",
                "account_key": self.account_key,
                "active_order_ids": [order.order_id for order in active_orders],
            }
        if trader._state_version != snapshot["version"]:
            return {
                "status": "reconciliation_required",
                "reason": "当前PaperTrader内存版本落后于持久化账户；请先显式刷新账户快照",
                "account_key": self.account_key,
                "worker_account_version": trader._state_version,
                "persisted_account_version": snapshot["version"],
            }
        if self.unified_portfolio_ledger is not None:
            try:
                ledger_report = self.unified_portfolio_ledger.audit_integrity()
                reference_report = self.unified_portfolio_ledger.audit_paper_references(
                    self.order_state_store, account_key=self.account_key,
                )
            except Exception as error:
                return {
                    "status": "reconciliation_required",
                    "reason": f"统一账户账本对账失败：{type(error).__name__}",
                    "account_key": self.account_key,
                }
            if (
                not isinstance(ledger_report, dict)
                or ledger_report.get("status") != "healthy"
                or ledger_report.get("new_entries_allowed") is not True
                or not isinstance(reference_report, dict)
                or reference_report.get("status") != "healthy"
                or reference_report.get("new_entries_allowed") is not True
            ):
                return {
                    "status": "reconciliation_required",
                    "reason": "统一账户现金流水与订单/持仓引用未通过对账，禁止新开仓",
                    "account_key": self.account_key,
                    "ledger_audit": ledger_report,
                    "paper_reference_audit": reference_report,
                }
        return {
            "status": "ready",
            "mode": "paper_only",
            "account_key": self.account_key,
            "account_version": snapshot["version"],
            "active_order_count": 0,
            "unified_ledger_audit": (
                "healthy" if self.unified_portfolio_ledger is not None else "not_configured"
            ),
        }

    def refresh_account_from_store(self):
        """仅在没有活动订单时显式刷新本实例账户快照，防止绕过未决订单对账。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            return {
                "status": "rejected",
                "reason": "账户刷新要求PaperTrader与服务共享同一SQLite存储",
            }
        active_orders = self.order_state_store.list_orders(active_only=True, account_key=self.account_key)
        if active_orders:
            return {
                "status": "reconciliation_required",
                "reason": "存在未终结订单，必须先完成订单核对，禁止直接刷新账户",
                "active_order_ids": [order.order_id for order in active_orders],
            }
        try:
            refreshed = trader.refresh_from_store()
        except (ValueError, RuntimeError) as error:
            return {
                "status": "reconciliation_required",
                "reason": f"持久化账户刷新失败：{error}",
            }
        return {"status": "refreshed", **refreshed}

    def get_market_data_health(self, now_ms=None):
        """返回行情质量、各交易对新鲜度和陈旧数据告警。"""
        return self.market_data_monitor.snapshot(now_ms=now_ms)

    def dispatch_market_data_alerts(self, dispatcher, now_ms=None):
        """显式分发行情监控告警；健康快照和只读查询不会触发通知。"""
        return self.market_data_monitor.dispatch_alerts(
            dispatcher,
            now_ms=now_ms,
        )

    def dispatch_account_risk_alerts(self, dispatcher):
        """显式分发模拟账户风险状态；只读检查，不改变风控或交易状态。"""
        dispatch = getattr(dispatcher, "dispatch", None)
        if not callable(dispatch):
            raise ValueError("dispatcher必须提供dispatch方法")

        trader = self.trading_engine.paper_trader
        risk = trader.account_risk_manager.snapshot()
        if not isinstance(risk, dict):
            raise ValueError("账户风险快照格式无效")

        control = self.order_state_store.get_account_control(self.account_key)
        if not isinstance(control, dict) or not isinstance(control.get("paused"), bool):
            raise RuntimeError("模拟账户控制状态不可读取或格式无效")

        events = []
        position = trader.position
        symbol = position.symbol if position is not None else None

        if trader.bankrupt:
            events.append({
                "category": "account_bankrupt",
                "severity": "critical",
                "symbol": symbol,
                "message": "模拟账户已进入破产状态，禁止继续开仓",
                "details": {"account_key": self.account_key, "balance": trader.balance},
            })

        if control["paused"]:
            events.append({
                "category": "account_trading_paused",
                "severity": "warning",
                "symbol": symbol,
                "message": "模拟账户已暂停新开仓",
                "details": {
                    "account_key": self.account_key,
                    "reason": control.get("reason") or "未提供暂停原因",
                    "control_version": control.get("version"),
                },
            })

        if risk.get("consecutive_losses", 0) >= trader.max_consecutive_losses:
            events.append({
                "category": "consecutive_loss_limit",
                "severity": "critical",
                "symbol": symbol,
                "message": "模拟账户连续亏损达到风控上限，已暂停新开仓",
                "details": {
                    "account_key": self.account_key,
                    "consecutive_losses": risk["consecutive_losses"],
                    "limit": trader.max_consecutive_losses,
                },
            })

        if risk.get("daily_halted") and (
            risk.get("consecutive_losses", 0) < trader.max_consecutive_losses
        ):
            events.append({
                "category": "daily_loss_limit",
                "severity": "critical",
                "symbol": symbol,
                "message": "模拟账户当日累计亏损达到风控上限，已暂停新开仓",
                "details": {
                    "account_key": self.account_key,
                    "daily_net_pnl": risk.get("daily_net_pnl"),
                    "day_start_balance": risk.get("day_start_balance"),
                    "halt_reason": risk.get("halt_reason"),
                },
            })

        return [dispatch(event) for event in events]

    def dispatch_order_execution_alerts(
        self, dispatcher, *, now=None, max_pending_seconds=60, limit=5000,
    ):
        """显式分发模拟订单终态失败和长时间未完成告警；只读、不重试订单。"""
        dispatch = getattr(dispatcher, "dispatch", None)
        if not callable(dispatch):
            raise ValueError("dispatcher必须提供dispatch方法")
        if (
            isinstance(max_pending_seconds, bool)
            or not isinstance(max_pending_seconds, (int, float))
            or not math.isfinite(float(max_pending_seconds))
            or not 1 <= float(max_pending_seconds) <= 86400
        ):
            raise ValueError("max_pending_seconds必须在1到86400秒之间")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5000:
            raise ValueError("limit必须在1到5000之间")
        current_time = time.time() if now is None else now
        if (
            isinstance(current_time, bool)
            or not isinstance(current_time, (int, float))
            or not math.isfinite(float(current_time))
            or current_time < 0
        ):
            raise ValueError("now必须是有限非负时间戳")

        orders = self.order_state_store.list_orders(
            active_only=False,
            limit=limit,
            account_key=self.account_key,
        )
        events = []
        pending_statuses = {"NEW", "SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}
        for order in orders:
            intent = self.order_state_store.get_order_intent(
                self.account_key, order.order_id,
            )
            if intent is None:
                # legacy孤儿订单不归属当前账户，不能跨账户告警。
                continue

            if order.status in {"REJECTED", "EXPIRED"}:
                category = (
                    "paper_order_rejected"
                    if order.status == "REJECTED"
                    else "paper_order_expired"
                )
                reason = order.rejection_reason or "未提供原因"
                events.append({
                    "category": category,
                    "severity": "critical",
                    "symbol": order.symbol,
                    "message": f"模拟订单{order.order_id}进入{order.status}终态",
                    "details": {
                        "account_key": self.account_key,
                        "order_id": order.order_id,
                        "status": order.status,
                        "side": order.side,
                        "quantity": order.quantity,
                        "filled_quantity": order.filled_quantity,
                        "rejection_reason": reason[:256],
                    },
                })
                continue

            if order.status not in pending_statuses:
                continue
            age_seconds = float(current_time) - float(order.updated_at)
            if age_seconds < float(max_pending_seconds):
                continue
            events.append({
                "category": "paper_order_stale",
                "severity": (
                    "critical" if order.status == "CANCEL_PENDING" else "warning"
                ),
                "symbol": order.symbol,
                "message": f"模拟订单{order.order_id}长时间未完成",
                "details": {
                    "account_key": self.account_key,
                    "order_id": order.order_id,
                    "status": order.status,
                    "age_seconds": round(age_seconds, 3),
                    "max_pending_seconds": float(max_pending_seconds),
                    "filled_quantity": order.filled_quantity,
                    "remaining_quantity": order.remaining_quantity,
                },
            })

        return [dispatch(event) for event in events]

    def close(self):
        """先封闭服务生命周期，再停止持仓保护和租约心跳；不修改账户或订单。"""
        with self._position_guard_lock:
            self._position_guard_closed = True
        if not self.stop_position_guard(timeout=5.0):
            # 监控线程仍可能正在处理REST报价并触发模拟平仓；
            # 此时不能释放账户租约，否则线程可能在租约外写账。
            raise RuntimeError("独立持仓保护线程未能在期限内退出，拒绝释放账户租约")
        self._lease_heartbeat_stop.set()
        heartbeat = self._lease_heartbeat_thread
        # 不使用有界join：若SQLite续租仍在执行，必须等它结束后才能释放。
        # 否则一个迟到的renew可能在close返回后延长已释放的租约。
        if heartbeat is not None and heartbeat is not threading.current_thread():
            heartbeat.join()
        with self._lease_lock:
            if not self.require_account_lease:
                return False
            # release是owner-scoped：即使心跳已将本地状态标记为失效，也应尝试清理
            # 本owner遗留的租约；若已被接管，不会删除新owner的租约。
            released = self.order_state_store.release_account_lease(
                self.account_key, self.account_lease_owner_id
            )
            self._account_lease_acquired = False
            # 保留PaperTrader中的旧owner标识。租约释放/被接管后，旧trader的直接
            # 写入仍会被SQLite fencing拒绝，不能通过清空owner退化为无租约写入。
            return released

    def evaluate_symbol(
        self,
        symbol,
        interval="5m",
        limit=100,
        is_altcoin=False,
        execute=False,
        timeframe_klines=None,
    ):
        """获取已收盘K线并分析；可选传入更高周期确认K线。"""

        if not isinstance(execute, bool):
            return {
                "status": "rejected",
                "reason": "execute 必须是布尔值",
            }

        execution_blocked = None

        if not isinstance(symbol, str) or not symbol.strip():
            return {
                "status": "rejected",
                "reason": "交易对名称无效",
            }

        symbol = symbol.strip().upper()

        if execute:
            account_control = self.order_state_store.get_account_control(self.account_key)
            if account_control["paused"]:
                execution_blocked = {
                    "stage": "account_pause",
                    "reason": account_control["reason"] or "模拟账户已暂停新开仓",
                }
                # 暂停只阻止新开仓，不停止市场观察和策略分析。
                # 暂停时不依赖执行就绪状态；订单登记层仍保留原子暂停校验。
                execute = False
            else:
                readiness = self.get_execution_readiness()
                if readiness.get("status") != "ready":
                    return readiness

        if not isinstance(is_altcoin, bool):
            return {
                "status": "rejected",
                "reason": "is_altcoin 必须是布尔值",
            }

        try:
            klines_result = self.kline_provider.fetch_and_cache(
                symbol=symbol,
                interval=interval,
                limit=limit,
            )
        except Exception as error:
            return {
                "status": "error",
                "reason": f"历史K线请求或校验失败：{error}",
                "stage": "klines",
            }

        if not isinstance(klines_result, dict):
            return {
                "status": "error",
                "reason": "历史K线接口返回格式无效",
                "stage": "klines",
            }

        if klines_result.get("status") != "success":
            return {
                "status": "error",
                "reason": klines_result.get(
                    "message",
                    "历史K线获取失败",
                ),
                "stage": "klines",
            }

        if timeframe_klines is None and self.confirmation_intervals:
            timeframe_klines = {}
            base_interval_ms = self._confirmation_interval_ms.get(interval)
            if base_interval_ms is None:
                return {
                    "status": "hold",
                    "symbol": symbol,
                    "decision": "HOLD",
                    "reasons": ["基础K线周期不受支持，无法执行多周期确认"],
                }
            for confirmation_interval in self.confirmation_intervals:
                if self._confirmation_interval_ms[confirmation_interval] <= base_interval_ms:
                    return {
                        "status": "hold",
                        "symbol": symbol,
                        "decision": "HOLD",
                        "reasons": [f"{confirmation_interval}不是基础周期{interval}的更高周期"],
                    }
                try:
                    confirmation_result = self.kline_provider.fetch_and_cache(
                        symbol=symbol,
                        interval=confirmation_interval,
                        limit=100,
                    )
                except Exception as error:
                    return {
                        "status": "hold",
                        "symbol": symbol,
                        "decision": "HOLD",
                        "reasons": [f"{confirmation_interval}确认行情获取失败：{error}"],
                    }
                if (
                    not isinstance(confirmation_result, dict)
                    or confirmation_result.get("status") != "success"
                    or not isinstance(confirmation_result.get("data"), list)
                ):
                    return {
                        "status": "hold",
                        "symbol": symbol,
                        "decision": "HOLD",
                        "reasons": [f"{confirmation_interval}确认行情不可用，暂不交易"],
                    }
                timeframe_klines[confirmation_interval] = confirmation_result["data"]

        try:
            analysis = self.trading_engine.analyze(
                symbol=symbol,
                klines=klines_result.get("data"),
                interval=interval,
                is_altcoin=is_altcoin,
                timeframe_klines=timeframe_klines,
            )
        except Exception as error:
            result = {
                "status": "hold",
                "symbol": symbol,
                "decision": "HOLD",
                "reasons": [f"策略分析异常，已停止交易：{error}"],
                "stage": "analysis",
            }
            if execution_blocked is not None:
                result.update({
                    "execution_blocked": True,
                    "execution_block_reason": execution_blocked["reason"],
                    "execution_block_stage": execution_blocked["stage"],
                })
            return result

        if not isinstance(analysis, dict):
            result = {
                "status": "hold",
                "symbol": symbol,
                "decision": "HOLD",
                "reasons": ["策略分析接口返回格式无效"],
            }
            if execution_blocked is not None:
                result.update({
                    "execution_blocked": True,
                    "execution_block_reason": execution_blocked["reason"],
                    "execution_block_stage": execution_blocked["stage"],
                })
            return result

        if analysis.get("status") != "success":
            if execution_blocked is not None:
                return {
                    **analysis,
                    "execution_blocked": True,
                    "execution_block_reason": execution_blocked["reason"],
                    "execution_block_stage": execution_blocked["stage"],
                }
            return analysis

        if not execute:
            if execution_blocked is not None:
                return {
                    **analysis,
                    "execution_blocked": True,
                    "execution_block_reason": execution_blocked["reason"],
                    "execution_block_stage": execution_blocked["stage"],
                }
            return analysis

        active_orders = self.order_state_store.list_orders(
            active_only=True, account_key=self.account_key,
        )
        if active_orders:
            return {
                "status": "reconciliation_required",
                "reason": "模拟账户存在未终结订单，完成对账前禁止创建新订单",
                "active_order_ids": [order.order_id for order in active_orders],
                "analysis": analysis,
            }

        if self.trading_engine.paper_trader.position is not None:
            return {
                "status": "rejected",
                "reason": "模拟账户已有持仓，单仓位模式禁止重复开仓",
                "analysis": analysis,
            }

        stress_check = self.market_stress_guard.evaluate(
            klines_result.get("data"),
            is_altcoin=is_altcoin,
        )
        if (
            not isinstance(stress_check, dict)
            or stress_check.get("status") != "success"
            or stress_check.get("allowed") is not True
        ):
            return {
                "status": "rejected",
                "reason": (
                    stress_check.get("reason", "市场压力检测未通过")
                    if isinstance(stress_check, dict)
                    else "市场压力检测返回格式无效"
                ),
                "stage": "market_stress",
                "market_stress": stress_check,
                "analysis": analysis,
            }

        try:
            quote = self.price_source(symbol)
        except Exception as error:
            return {
                "status": "rejected",
                "reason": f"最新价格接口调用失败：{error}",
                "stage": "ticker",
                "analysis": analysis,
            }

        if not isinstance(quote, dict) or quote.get("status") != "success":
            return {
                "status": "rejected",
                "reason": (
                    quote.get("message", "最新价格获取失败")
                    if isinstance(quote, dict)
                    else "最新价格接口返回格式无效"
                ),
                "stage": "ticker",
                "analysis": analysis,
            }

        if quote.get("symbol") != symbol:
            return {
                "status": "rejected",
                "reason": "最新价格交易对与请求交易对不一致",
                "stage": "ticker",
                "analysis": analysis,
            }

        if not self.market_data_monitor.check(quote):
            return {
                "status": "rejected",
                "reason": "最新价格重复、过期或时间戳倒退",
                "stage": "ticker",
                "analysis": analysis,
            }

        if self.spot_price_source is not None:
            try:
                spot_quote = self.spot_price_source(symbol)
            except Exception as error:
                return {
                    "status": "rejected",
                    "reason": f"现货价格接口调用失败：{error}",
                    "stage": "cross_source",
                    "analysis": analysis,
                }
            if (
                not isinstance(spot_quote, dict)
                or spot_quote.get("status") != "success"
                or spot_quote.get("symbol") != symbol
            ):
                return {
                    "status": "rejected",
                    "reason": (
                        spot_quote.get("message", "现货价格获取失败")
                        if isinstance(spot_quote, dict)
                        else "现货价格接口返回格式无效"
                    ),
                    "stage": "cross_source",
                    "analysis": analysis,
                }

            received_at_ms = int(time.time() * 1000)

            def normalize_source_timestamp_ms(value):
                # The cross-source guard requires exchange/source event time.
                # Never substitute local receipt time for a missing source timestamp.
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                ):
                    return None
                try:
                    numeric = float(value)
                except (TypeError, ValueError, OverflowError):
                    return None
                if not math.isfinite(numeric) or numeric <= 0:
                    return None
                # Match MarketDataMonitor's documented epoch seconds/ms boundary.
                if numeric <= 100_000_000_000:
                    numeric *= 1000
                if not math.isfinite(numeric):
                    return None
                return int(round(numeric))

            spot_timestamp_raw = spot_quote.get(
                "timestamp_ms",
                spot_quote.get("timestamp"),
            )
            perpetual_timestamp_raw = quote.get(
                "timestamp_ms",
                quote.get("timestamp"),
            )
            cross_check = self.cross_source_price_guard.check(
                {
                    "symbol": symbol,
                    "price": spot_quote.get("price"),
                    "timestamp_ms": normalize_source_timestamp_ms(
                        spot_timestamp_raw
                    ),
                },
                {
                    "symbol": symbol,
                    "price": quote.get("price"),
                    "timestamp_ms": normalize_source_timestamp_ms(
                        perpetual_timestamp_raw
                    ),
                },
                now_ms=received_at_ms,
            )
            if not cross_check.get("allowed"):
                return {
                    "status": "rejected",
                    "reason": cross_check.get(
                        "reason", "跨源价格风险检查未通过",
                    ),
                    "stage": "cross_source",
                    "cross_source": cross_check,
                    "analysis": analysis,
                }

        threshold = (
            self.max_altcoin_price_jump_pct
            if is_altcoin
            else self.max_price_jump_pct
        )

        try:
            price_jump = is_price_jump(
                klines_result["data"][-1]["close"],
                quote["price"],
                threshold,
            )
        except (KeyError, IndexError, TypeError, ValueError):
            return {
                "status": "rejected",
                "reason": "价格异动检测数据无效",
                "stage": "anomaly",
                "analysis": analysis,
            }

        if price_jump:
            return {
                "status": "rejected",
                "reason": "最新价格出现异常跳变，暂停追价开仓",
                "stage": "anomaly",
                "analysis": analysis,
            }

        try:
            if self.depth_websocket is not None:
                # 注入的深度流仅允许消费已同步且新鲜的本地订单簿；
                # stale/gap/error 均 fail closed，绝不回退到另一份 REST 盘口。
                order_book = self.depth_websocket.get_book(
                    symbol, max_age_ms=self.max_depth_book_age_ms,
                )
                if (
                    not isinstance(order_book, dict)
                    or order_book.get("status") != "success"
                    or order_book.get("synchronized") is not True
                    or not _valid_nonnegative_timestamp(order_book.get("age_ms"))
                    or order_book.get("age_ms") > self.max_depth_book_age_ms
                    or not _valid_nonnegative_timestamp(order_book.get("timestamp"))
                    or isinstance(order_book.get("last_update_id"), bool)
                    or not isinstance(order_book.get("last_update_id"), int)
                    or order_book.get("last_update_id") < 0
                    or order_book.get("symbol") != symbol
                ):
                    return {
                        "status": "rejected",
                        "reason": (
                            order_book.get("message", "实时订单簿未同步或已过期")
                            if isinstance(order_book, dict)
                            else "实时订单簿返回格式无效"
                        ),
                        "stage": "order_book",
                        "analysis": analysis,
                    }
            else:
                order_book = self.order_book_source(symbol)
        except Exception as error:
            return {
                "status": "rejected",
                "reason": f"订单簿接口调用失败：{error}",
                "stage": "order_book",
                "analysis": analysis,
            }

        if (
            not isinstance(order_book, dict)
            or order_book.get("status") != "success"
        ):
            return {
                "status": "rejected",
                "reason": (
                    order_book.get("message", "订单簿获取失败")
                    if isinstance(order_book, dict)
                    else "订单簿接口返回格式无效"
                ),
                "stage": "order_book",
                "analysis": analysis,
            }

        order_context = {}

        def register_paper_order(symbol, side, quantity, entry_price, decision_context=None):
            order_id = uuid.uuid4().hex
            created_at = time.time()
            context = decision_context if isinstance(decision_context, dict) else {}
            v2_evidence = _build_open_v2_notional_evidence(
                symbol,
                quantity,
                context,
                self.contract_metadata_source,
                max_book_age_ms=self.max_depth_book_age_ms,
            )
            intent = {
                **v2_evidence,
                "decision_timestamp": context.get("decision_timestamp"),
                "decision_timestamp_unit": context.get("decision_timestamp_unit"),
                "arrival_mid_price": context.get("arrival_mid_price"),
                "market_regime": context.get("market_regime"),
                "market_regime_version": context.get("market_regime_version"),
                "orderbook_snapshot_timestamp": context.get("orderbook_snapshot_timestamp"),
                "orderbook_snapshot_timestamp_unit": context.get("orderbook_snapshot_timestamp_unit"),
                "orderbook_snapshot_age_ms": context.get("orderbook_snapshot_age_ms"),
                "spread_bps": context.get("spread_bps"),
                "bid_depth_usdt": context.get("bid_depth_usdt"),
                "ask_depth_usdt": context.get("ask_depth_usdt"),
                "decision_context_version": context.get("decision_context_version", 1),
                "intent_type": "OPEN",
                "symbol": symbol,
                "side": side,
                "quantity": float(quantity),
                "stop_loss": float(analysis["stop_loss"]),
                "take_profit": (
                    None if analysis.get("take_profit") is None
                    else float(analysis["take_profit"])
                ),
                "is_altcoin": analysis["is_altcoin"],
                "short_approved": analysis["short_approved"],
            }
            submitted = self.order_state_store.register_open_order_with_intent(
                order_id=order_id,
                symbol=symbol,
                side="BUY" if side == "long" else "SELL",
                quantity=quantity,
                account_key=self.account_key,
                intent=intent,
                expected_account_version=self.trading_engine.paper_trader._state_version,
                created_at=created_at,
                lease_owner_id=(self.account_lease_owner_id if self.require_account_lease and self._account_lease_acquired else None),
            )
            order_context["order_id"] = order_id
            order_context["submitted_at"] = created_at
            return {
                "order_id": order_id,
                "version": submitted.version,
                "fill_event_id": f"{order_id}:atomic-fill",
            }

        try:
            result = self.trading_engine.execute(
                analysis=analysis,
                entry_price=quote.get("price"),
                entry_timestamp=quote.get("timestamp"),
                entry_symbol=quote.get("symbol"),
                order_book=order_book,
                order_registered_callback=register_paper_order,
            )
        except PaperTradingPausedError as error:
            return {
                "status": "rejected",
                "reason": str(error),
                "stage": "account_pause",
                "analysis": analysis,
            }
        except RuntimeError as error:
            order_id = order_context.get("order_id")
            if order_id is None:
                raise
            return {
                "status": "reconciliation_required",
                "reason": f"账户与订单原子提交失败，禁止重放：{error}",
                "order_id": order_id,
                "account_position_open": (
                    self.trading_engine.paper_trader.position is not None
                ),
            }

        order_id = order_context.get("order_id")
        if order_id is None:
            return result

        try:
            if result.get("status") == "executed":
                persisted_order = self.order_state_store.get_order_for_account(self.account_key, order_id)
                if persisted_order is not None and persisted_order.status == "FILLED":
                    return {**result, "order_id": order_id}
                self.order_state_store.apply_event(
                    account_key=self.account_key,
                    lease_owner_id=(self.account_lease_owner_id if self.require_account_lease and self._account_lease_acquired else None),
                    order_id=order_id,
                    event_id=f"{order_id}:filled",
                    status="FILLED",
                    filled_quantity=result["quantity"],
                    average_fill_price=result["entry_price"],
                    event_time=max(time.time(), order_context["submitted_at"]),
                )
                return {**result, "order_id": order_id}

            reason = result.get("reason", "模拟执行未完成")
            self.order_state_store.apply_event(
                account_key=self.account_key,
                lease_owner_id=(self.account_lease_owner_id if self.require_account_lease and self._account_lease_acquired else None),
                order_id=order_id,
                event_id=f"{order_id}:rejected",
                status="REJECTED",
                rejection_reason=str(reason),
                event_time=max(time.time(), order_context["submitted_at"]),
            )
            return {**result, "order_id": order_id}
        except Exception as error:
            # 非共享存储模式仍可能出现跨存储不一致；保留SUBMITTED状态，
            # 要求人工核对，禁止自动重放。
            return {
                "status": "reconciliation_required",
                "reason": f"订单状态落库失败，禁止自动重放：{error}",
                "order_id": order_id,
                "account_position_open": (
                    self.trading_engine.paper_trader.position is not None
                ),
            }


    def pause_new_entries(
        self, reason: str = "operator pause", *, actor: str = "service",
    ) -> dict:
        """持久化暂停本账户新开仓；不自动撤销已有订单或平仓。"""
        if not isinstance(actor, str) or not actor.strip() or len(actor.strip()) > 128:
            raise ValueError("actor必须是1到128字符")
        current = self.order_state_store.get_account_control(self.account_key)
        control = self.order_state_store.set_account_trading_paused(
            self.account_key, True, reason=reason,
            expected_version=current["version"], actor=actor.strip(),
            lease_owner_id=(
                self.account_lease_owner_id
                if self.require_account_lease and self._account_lease_acquired
                else None
            ),
        )
        active_open_order_ids = []
        for order in self.order_state_store.list_orders(active_only=True, account_key=self.account_key):
            intent = self.order_state_store.get_order_intent(self.account_key, order.order_id)
            if intent is not None and intent.get("intent_type") == "OPEN":
                active_open_order_ids.append(order.order_id)
        return {
            "status": "paused", "control": control,
            "active_open_order_ids": active_open_order_ids,
            "note": "暂停只阻止新开仓；已有开仓订单需人工核对/撤单，平仓仍可执行。",
        }

    def resume_new_entries(self, *, actor: str = "service") -> dict:
        """显式恢复新开仓；控制版本CAS避免旧worker覆盖暂停状态。"""
        if not isinstance(actor, str) or not actor.strip() or len(actor.strip()) > 128:
            raise ValueError("actor必须是1到128字符")
        current = self.order_state_store.get_account_control(self.account_key)
        control = self.order_state_store.set_account_trading_paused(
            self.account_key, False, expected_version=current["version"],
            actor=actor.strip(),
            lease_owner_id=(
                self.account_lease_owner_id
                if self.require_account_lease and self._account_lease_acquired
                else None
            ),
        )
        return {"status": "active", "control": control}

    def register_partial_open_order(
        self, symbol, side, quantity, *, stop_loss=None, take_profit=None,
        is_altcoin=False, short_approved=False,
    ):
        """注册并持久化开仓intent；所有成交回报均以此intent为唯一参数来源。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            return {"status": "rejected", "reason": "部分成交要求账户与订单共享同一SQLite存储"}
        if trader.position is not None:
            return {"status": "rejected", "reason": "单仓位模式下已有持仓，禁止注册新开仓"}
        if not isinstance(symbol, str) or not symbol.strip():
            return {"status": "rejected", "reason": "交易对无效"}
        symbol = symbol.strip().upper()
        if side not in {"long", "short"}:
            return {"status": "rejected", "reason": "开仓方向必须是long或short"}
        if side == "short" and not trader.allow_short:
            return {"status": "rejected", "reason": "普通模拟账户默认禁止做空"}
        if side == "short" and short_approved is not True:
            return {"status": "rejected", "reason": "做空开仓必须显式通过专项审核"}
        if not isinstance(is_altcoin, bool) or not isinstance(short_approved, bool):
            return {"status": "rejected", "reason": "风险审核标记必须是布尔值"}
        if isinstance(stop_loss, bool) or not isinstance(stop_loss, (int, float)) or not math.isfinite(float(stop_loss)) or stop_loss <= 0:
            return {"status": "rejected", "reason": "注册开仓订单必须持久化有效止损"}
        if take_profit is not None and (isinstance(take_profit, bool) or not isinstance(take_profit, (int, float)) or not math.isfinite(float(take_profit)) or take_profit <= 0):
            return {"status": "rejected", "reason": "止盈价格必须是有限正数"}
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, (int, float))
            or not math.isfinite(float(quantity))
            or quantity <= 0
        ):
            return {"status": "rejected", "reason": "订单数量必须是有限正数"}

        # 同一模拟账户只允许一个未完成开仓订单，避免两个订单竞相建立仓位。
        for active in self.order_state_store.list_orders(active_only=True, account_key=self.account_key):
            if active.side in {"BUY", "SELL"}:
                return {
                    "status": "rejected",
                    "reason": "存在未完成订单，需先完成或核对后再开仓",
                    "blocking_order_id": active.order_id,
                }

        order_id = uuid.uuid4().hex
        created_at = time.time()
        try:
            intent = {
                "intent_type": "OPEN", "symbol": symbol, "side": side,
                "quantity": float(quantity), "stop_loss": float(stop_loss),
                "take_profit": None if take_profit is None else float(take_profit),
                "is_altcoin": is_altcoin, "short_approved": short_approved,
            }
            submitted = self.order_state_store.register_open_order_with_intent(
                order_id=order_id, symbol=symbol,
                side="BUY" if side == "long" else "SELL",
                quantity=float(quantity), account_key=self.account_key,
                intent=intent, expected_account_version=trader._state_version,
                created_at=created_at,
                lease_owner_id=(self.account_lease_owner_id if self.require_account_lease and self._account_lease_acquired else None),
            )
        except PaperTradingPausedError as error:
            return {"status": "rejected", "reason": str(error), "stage": "account_pause"}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓订单注册结果不确定，禁止自动重试：{error}",
                "order_id": order_id,
            }
        return {
            "status": "submitted",
            "order_id": order_id,
            "version": submitted.version,
            "quantity": submitted.quantity,
            "remaining_quantity": submitted.remaining_quantity,
        }

    def _account_scoped_order_missing_result(self, order_id, *, purpose, missing_reason):
        """不区分订单不存在、其他账户订单和legacy孤儿订单，避免泄露跨账户订单存在性。"""
        return {
            "status": "reconciliation_required",
            "reason": f"{purpose}订单不存在或不属于当前账户，拒绝继续操作",
            "order_id": order_id,
        }

    @staticmethod
    def _restore_replayed_account_snapshot(trader, replay):
        """重复成交回报命中时，将同一SQLite事务读出的账户快照同步回当前worker。"""
        version = replay.get("account_version")
        state = replay.get("account_state")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise RuntimeError("重复成交回报缺少有效账户快照版本")
        if not isinstance(state, dict):
            raise RuntimeError("重复成交回报缺少有效账户快照内容")
        trader._load_state(payload=state)
        trader._state_version = version

    def apply_open_fill(
        self, order_id, fill_quantity, fill_price, *,
        expected_order_version, event_id, stop_loss=None,
        is_altcoin=None, short_approved=None, take_profit=None,
        event_time=None,
    ):
        """将一笔模拟撮合增量成交原子记入订单和普通模拟账户。"""
        if not _valid_positive_finite_number(fill_quantity):
            return {"status": "rejected", "reason": "fill_quantity必须是有限正数", "order_id": order_id}
        if not _valid_positive_finite_number(fill_price):
            return {"status": "rejected", "reason": "fill_price必须是有限正数", "order_id": order_id}
        if isinstance(expected_order_version, bool) or not isinstance(expected_order_version, int) or expected_order_version < 0:
            return {"status": "rejected", "reason": "expected_order_version必须是非负整数", "order_id": order_id}
        if not isinstance(event_id, str) or not event_id.strip():
            return {"status": "rejected", "reason": "event_id不能为空", "order_id": order_id}
        if event_time is not None and not _valid_nonnegative_timestamp(event_time):
            return {"status": "rejected", "reason": "event_time必须是有限非负数", "order_id": order_id}
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            return {"status": "rejected", "reason": "账户与订单未共享同一SQLite存储"}
        try:
            order = self.order_state_store.get_order_for_account(
                self.account_key, order_id
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓订单账本不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if order is None:
            return self._account_scoped_order_missing_result(
                order_id, purpose="开仓", missing_reason="开仓订单不存在",
            )
        try:
            record = self.order_state_store.get_order_intent(self.account_key, order_id)
        except ValueError as error:
            return {"status": "reconciliation_required", "reason": f"开仓intent损坏，禁止成交：{error}", "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓intent存储不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if record is None or record["intent_type"] != "OPEN":
            return {"status": "reconciliation_required", "reason": "开仓订单缺少当前账户的持久化intent，禁止成交", "order_id": order_id}
        intent = record["payload"]
        if intent.get("symbol") != order.symbol or not math.isclose(intent.get("quantity", 0), order.quantity, rel_tol=1e-9, abs_tol=1e-12):
            return {"status": "reconciliation_required", "reason": "开仓intent与订单不匹配，禁止成交", "order_id": order_id}
        for supplied, persisted, label in (
            (stop_loss, intent["stop_loss"], "stop_loss"),
            (take_profit, intent["take_profit"], "take_profit"),
            (is_altcoin, intent["is_altcoin"], "is_altcoin"),
            (short_approved, intent["short_approved"], "short_approved"),
        ):
            if supplied is not None and supplied != persisted:
                return {"status": "rejected", "reason": f"成交回报参数不得覆盖已持久化{label}", "order_id": order_id}

        try:
            replay_price = float(fill_price) * (
                1 + trader.slippage_rate if order.side == "BUY"
                else 1 - trader.slippage_rate
            )
            replay = self.order_state_store.get_fill_event_replay(
                self.account_key, order_id, fill_quantity, replay_price, event_id,
                fill_fee=(replay_price * float(fill_quantity) * trader.fee_rate),
            )
        except ValueError as error:
            return {"status": "rejected", "reason": str(error), "order_id": order_id}
        except RuntimeError as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓成交幂等记录与订单/账户账本不一致：{error}",
                "order_id": order_id,
            }
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓成交幂等记录不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if replay is not None:
            try:
                self._restore_replayed_account_snapshot(trader, replay)
            except Exception as error:
                return {
                    "status": "reconciliation_required",
                    "reason": f"重复开仓成交的账户快照无法安全同步：{type(error).__name__}",
                    "order_id": order_id,
                }
            return {
                "status": "duplicate", "order": replay["order"],
                "position": trader.position, "balance": trader.balance,
                "account_version": replay["account_version"],
                "order_id": order_id,
                "remaining_quantity": replay["order"].remaining_quantity,
            }

        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            return {
                "status": "rejected",
                "reason": "订单状态不允许新增成交",
                "order_status": order.status,
            }
        try:
            result = trader.apply_partial_open_fill(
                order_id,
                fill_quantity,
                fill_price,
                expected_order_version=expected_order_version,
                event_id=event_id,
                stop_loss=intent["stop_loss"],
                is_altcoin=intent["is_altcoin"],
                short_approved=intent["short_approved"],
                take_profit=intent["take_profit"],
                event_time=event_time,
            )
        except RuntimeError as error:
            try:
                current_order = self.order_state_store.get_order_for_account(
                    self.account_key, order_id
                )
                current_order_status = (
                    current_order.status if current_order is not None else None
                )
                order_read_error = None
            except Exception as read_error:
                current_order_status = None
                order_read_error = type(read_error).__name__
            return {
                "status": "reconciliation_required",
                "reason": f"账户/订单版本或SQLite提交不一致，禁止自动重放：{error}",
                "order_id": order_id,
                "order_status": current_order_status,
                "order_read_error": order_read_error,
            }
        except (ValueError, KeyError) as error:
            return {"status": "rejected", "reason": str(error), "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"开仓成交提交出现未预期异常，状态未知，禁止重试：{type(error).__name__}",
                "order_id": order_id,
            }
        return {
            **result,
            "order_id": order_id,
            "remaining_quantity": result["order"].remaining_quantity,
        }

    def request_order_cancel(self, order_id, *, event_id, expected_order_version):
        """请求撤销未成交余量；不回滚已记账成交。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        try:
            order = self.order_state_store.get_order_for_account(
                self.account_key, order_id
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单前订单账本不可读取：{type(error).__name__}",
                "order_id": order_id,
            }
        if order is None:
            return self._account_scoped_order_missing_result(
                order_id, purpose="撤单", missing_reason="订单不存在",
            )
        try:
            intent_record = self.order_state_store.get_order_intent(self.account_key, order_id)
        except ValueError as error:
            return {"status": "reconciliation_required", "reason": f"订单intent损坏：{error}", "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单前订单intent不可读取：{type(error).__name__}",
                "order_id": order_id,
            }
        if intent_record is None:
            return {
                "status": "reconciliation_required",
                "reason": "订单缺少当前账户的持久化intent，禁止跨账户撤单",
                "order_id": order_id,
            }
        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED"}:
            return {"status": "rejected", "reason": "当前订单状态不允许请求撤单"}
        try:
            updated = self.order_state_store.apply_event(
                account_key=self.account_key,
                lease_owner_id=(self.account_lease_owner_id if self.require_account_lease and self._account_lease_acquired else None),
                order_id=order_id,
                event_id=event_id,
                status="CANCEL_PENDING",
                expected_version=expected_order_version,
                event_time=max(time.time(), order.updated_at),
            )
        except (ValueError, RuntimeError) as error:
            return {"status": "reconciliation_required", "reason": str(error), "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单请求提交结果未知：{type(error).__name__}",
                "order_id": order_id,
            }
        return {
            "status": "cancel_pending",
            "order_id": order_id,
            "version": updated.version,
            "filled_quantity": updated.filled_quantity,
            "remaining_quantity": updated.remaining_quantity,
        }

    def confirm_order_cancel(self, order_id, *, event_id, expected_order_version):
        """原子确认撤销剩余量，并同步持久化平仓订单解绑。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        try:
            order = self.order_state_store.get_order_for_account(
                self.account_key, order_id
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单确认前订单账本不可读取：{type(error).__name__}",
                "order_id": order_id,
            }
        if order is None:
            return self._account_scoped_order_missing_result(
                order_id, purpose="撤单确认", missing_reason="订单不存在",
            )
        if order.status not in {"CANCEL_PENDING", "CANCELLED"}:
            return {"status": "rejected", "reason": "订单未处于可确认撤单或幂等回放状态"}
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            return {
                "status": "reconciliation_required",
                "reason": "原子撤单要求账户快照与订单共享同一SQLite存储",
                "order_id": order_id,
            }

        try:
            intent_record = self.order_state_store.get_order_intent(self.account_key, order_id)
        except ValueError as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单intent损坏：{error}",
                "order_id": order_id,
            }
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"撤单确认前订单intent不可读取：{type(error).__name__}",
                "order_id": order_id,
            }
        if intent_record is None:
            return {
                "status": "reconciliation_required",
                "reason": "订单缺少当前账户的持久化intent，禁止跨账户确认撤单",
                "order_id": order_id,
            }

        # 已终态撤单只允许用同一event_id进行幂等回放；此时不能信任当前worker内存，
        # 必须从事务内返回的持久化账户快照恢复，避免把陈旧position重新写回数据库。
        if order.status == "CANCELLED":
            try:
                result = trader._persist_state(
                    paper_order_id=order_id,
                    paper_order_version=expected_order_version,
                    paper_order_event_id=event_id,
                    paper_order_event_time=max(time.time(), order.updated_at),
                    paper_order_cancel=True,
                )
            except (ValueError, RuntimeError) as error:
                return {
                    "status": "reconciliation_required",
                    "reason": f"撤单幂等回放无法安全恢复账户快照：{error}",
                    "order_id": order_id,
                }
            except Exception as error:
                return {
                    "status": "reconciliation_required",
                    "reason": f"撤单幂等回放结果未知：{type(error).__name__}",
                    "order_id": order_id,
                }
            if not result.get("idempotent_replay"):
                return {
                    "status": "reconciliation_required",
                    "reason": "已终态撤单未命中相同幂等事件",
                    "order_id": order_id,
                }
            replay_order = result["order"]
            return {
                "status": "duplicate",
                "order_id": order_id,
                "version": replay_order.version,
                "filled_quantity": replay_order.filled_quantity,
                "remaining_quantity": replay_order.remaining_quantity,
                "idempotent_replay": True,
            }

        next_position = trader.position
        try:
            if intent_record["intent_type"] == "CLOSE":
                intent = intent_record["payload"]
                if (
                    next_position is None
                    or next_position.position_id != intent.get("position_identity")
                ):
                    return {
                        "status": "reconciliation_required",
                        "reason": "平仓撤单intent与当前持仓身份不一致",
                        "order_id": order_id,
                    }
                if next_position.close_order_id == order_id:
                    next_position = type(next_position)(**{
                        **next_position.__dict__,
                        "close_order_id": None,
                        "close_order_filled_quantity": 0.0,
                    })
            result = trader._persist_state(
                position=next_position,
                paper_order_id=order_id,
                paper_order_version=expected_order_version,
                paper_order_event_id=event_id,
                paper_order_event_time=max(time.time(), order.updated_at),
                paper_order_cancel=True,
            )
            trader.position = next_position
        except (ValueError, RuntimeError) as error:
            return {
                "status": "reconciliation_required",
                "reason": f"原子撤单/持仓解绑失败：{error}",
                "order_id": order_id,
            }
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"原子撤单提交结果未知：{type(error).__name__}",
                "order_id": order_id,
            }

        updated = result["order"]
        return {
            "status": "cancelled",
            "order_id": order_id,
            "version": updated.version,
            "filled_quantity": updated.filled_quantity,
            "remaining_quantity": updated.remaining_quantity,
            "idempotent_replay": result["idempotent_replay"],
        }

    def register_partial_close_order(self, quantity=None, *, reason="manual"):
        """注册并绑定部分平仓纸面订单；不向交易所发送任何请求。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        position = trader.position
        if position is None:
            return {"status": "rejected", "reason": "当前没有持仓"}
        if trader.state_store is not self.order_state_store:
            return {"status": "rejected", "reason": "部分平仓要求账户与订单共享同一SQLite存储"}
        if not isinstance(reason, str) or not reason.strip():
            return {"status": "rejected", "reason": "平仓原因无效"}
        if quantity is None:
            quantity = position.quantity
        if (
            isinstance(quantity, bool)
            or not isinstance(quantity, (int, float))
            or not math.isfinite(float(quantity))
            or quantity <= 0
            or quantity > position.quantity + 1e-12
        ):
            return {"status": "rejected", "reason": "平仓订单数量必须大于零且不能超过剩余持仓"}
        if position.close_order_id is not None:
            prior = self.order_state_store.get_order_for_account(self.account_key, position.close_order_id)
            if prior is None:
                return {
                    "status": "reconciliation_required",
                    "reason": "持仓引用的平仓订单不存在，禁止创建新订单",
                    "order_id": position.close_order_id,
                }
            if not prior.is_terminal:
                return {
                    "status": "rejected",
                    "reason": "已有活动平仓订单，禁止重叠提交",
                    "order_id": prior.order_id,
                }
            position = type(position)(
                **{
                    **position.__dict__,
                    "close_order_id": None,
                    "close_order_filled_quantity": 0.0,
                }
            )
            try:
                trader._persist_state(position=position)
            except (ValueError, RuntimeError) as error:
                return {"status": "reconciliation_required", "reason": str(error)}
            trader.position = position

        order_id = uuid.uuid4().hex
        created_at = time.time()
        try:
            intent = {
                "intent_type": "CLOSE", "symbol": position.symbol,
                "side": position.side, "quantity": float(quantity),
                "reason": reason.strip(), "position_identity": position.position_id,
            }
            bound_position = type(position)(
                **{
                    **position.__dict__,
                    "close_order_id": order_id,
                    "close_order_filled_quantity": 0.0,
                }
            )
            result = trader._persist_state(
                position=bound_position,
                paper_order_registration={
                    "order_id": order_id,
                    "symbol": position.symbol,
                    "side": "SELL" if position.side == "long" else "BUY",
                    "quantity": float(quantity),
                    "intent": intent,
                    "created_at": created_at,
                },
            )
            trader.position = bound_position
            submitted = result["order"]
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓订单注册/绑定结果不确定，禁止自动重试：{error}",
                "order_id": order_id,
            }
        return {
            "status": "submitted",
            "order_id": order_id,
            "version": submitted.version,
            "quantity": submitted.quantity,
            "remaining_quantity": submitted.remaining_quantity,
        }

    def apply_close_fill(
        self, order_id, fill_quantity, fill_price, *,
        expected_order_version, event_id, reason="manual", event_time=None,
    ):
        """将部分或全部平仓增量成交原子写入普通模拟账户。"""
        if not _valid_positive_finite_number(fill_quantity):
            return {"status": "rejected", "reason": "fill_quantity必须是有限正数", "order_id": order_id}
        if not _valid_positive_finite_number(fill_price):
            return {"status": "rejected", "reason": "fill_price必须是有限正数", "order_id": order_id}
        if isinstance(expected_order_version, bool) or not isinstance(expected_order_version, int) or expected_order_version < 0:
            return {"status": "rejected", "reason": "expected_order_version必须是非负整数", "order_id": order_id}
        if not isinstance(event_id, str) or not event_id.strip():
            return {"status": "rejected", "reason": "event_id不能为空", "order_id": order_id}
        if event_time is not None and not _valid_nonnegative_timestamp(event_time):
            return {"status": "rejected", "reason": "event_time必须是有限非负数", "order_id": order_id}
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.state_store is not self.order_state_store:
            return {"status": "rejected", "reason": "账户与订单未共享同一SQLite存储"}
        try:
            order = self.order_state_store.get_order_for_account(
                self.account_key, order_id
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓订单账本不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if order is None:
            return self._account_scoped_order_missing_result(
                order_id, purpose="平仓", missing_reason="平仓订单不存在",
            )
        try:
            record = self.order_state_store.get_order_intent(self.account_key, order_id)
        except ValueError as error:
            return {"status": "reconciliation_required", "reason": f"平仓intent损坏：{error}", "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓intent存储不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if record is None or record["intent_type"] != "CLOSE":
            return {"status": "reconciliation_required", "reason": "平仓订单缺少当前账户的持久化intent", "order_id": order_id}
        intent = record["payload"]
        if reason != "manual" and reason != intent["reason"]:
            return {"status": "rejected", "reason": "成交回报不得覆盖持久化平仓原因", "order_id": order_id}
        try:
            replay_price = float(fill_price) * (
                1 - trader.slippage_rate if order.side == "SELL"
                else 1 + trader.slippage_rate
            )
            replay = self.order_state_store.get_fill_event_replay(
                self.account_key, order_id, fill_quantity, replay_price, event_id,
                fill_fee=(replay_price * float(fill_quantity) * trader.fee_rate),
            )
        except ValueError as error:
            return {"status": "rejected", "reason": str(error), "order_id": order_id}
        except RuntimeError as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓成交幂等记录与订单/账户账本不一致：{error}",
                "order_id": order_id,
            }
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓成交幂等记录不可读取，禁止成交：{type(error).__name__}",
                "order_id": order_id,
            }
        if replay is not None:
            try:
                self._restore_replayed_account_snapshot(trader, replay)
            except Exception as error:
                return {
                    "status": "reconciliation_required",
                    "reason": f"重复平仓成交的账户快照无法安全同步：{type(error).__name__}",
                    "order_id": order_id,
                }
            return {
                "status": "duplicate", "order": replay["order"],
                "position": trader.position, "balance": trader.balance,
                "account_version": replay["account_version"],
                "order_id": order_id,
            }
        position = trader.position
        if position is None or position.position_id != intent.get("position_identity"):
            return {"status": "reconciliation_required", "reason": "平仓intent绑定的持仓身份与当前持仓不一致", "order_id": order_id}
        if intent.get("symbol") != order.symbol or not math.isclose(intent.get("quantity", 0), order.quantity, rel_tol=1e-9, abs_tol=1e-12):
            return {"status": "reconciliation_required", "reason": "平仓intent与订单不匹配", "order_id": order_id}
        if reason != "manual" and reason != intent["reason"]:
            return {"status": "rejected", "reason": "成交回报不得覆盖持久化平仓原因", "order_id": order_id}
        if order.status not in {"SUBMITTED", "PARTIALLY_FILLED", "CANCEL_PENDING"}:
            return {
                "status": "rejected",
                "reason": "平仓订单状态不允许新增成交",
                "order_status": order.status,
            }
        try:
            result = trader.apply_partial_close_fill(
                order_id,
                fill_quantity,
                fill_price,
                expected_order_version=expected_order_version,
                event_id=event_id,
                reason=intent["reason"],
                event_time=event_time,
            )
        except RuntimeError as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓账户/订单版本或SQLite提交不一致，禁止自动重放：{error}",
                "order_id": order_id,
            }
        except (ValueError, KeyError) as error:
            return {"status": "rejected", "reason": str(error), "order_id": order_id}
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"平仓成交提交出现未预期异常，状态未知，禁止重试：{type(error).__name__}",
                "order_id": order_id,
            }
        return {**result, "order_id": order_id}

    def _make_close_order_callback(self, order_context):
        """原子注册平仓订单、intent、SUBMITTED事件与持仓快照绑定。"""

        def register_close_order(symbol, side, quantity, exit_price, reason):
            order_id = uuid.uuid4().hex
            created_at = time.time()
            trader = self.trading_engine.paper_trader
            current_position = trader.position
            if current_position is None:
                raise RuntimeError("平仓订单注册时持仓已不存在")
            intent = {
                "intent_type": "CLOSE", "symbol": symbol, "side": side,
                "quantity": float(quantity), "reason": str(reason),
                "position_identity": current_position.position_id,
            }
            bound_position = type(current_position)(
                **{
                    **current_position.__dict__,
                    "close_order_id": order_id,
                    "close_order_filled_quantity": 0.0,
                }
            )
            order_context["candidate_order_id"] = order_id
            result = trader._persist_state(
                position=bound_position,
                paper_order_registration={
                    "order_id": order_id,
                    "symbol": symbol,
                    "side": "SELL" if side == "long" else "BUY",
                    "quantity": float(quantity),
                    "intent": intent,
                    "created_at": created_at,
                },
            )
            trader.position = bound_position
            submitted = result["order"]
            if submitted.status != "SUBMITTED":
                raise RuntimeError("原子平仓订单未能进入SUBMITTED状态")
            order_context["order_id"] = order_id
            order_context["submitted_at"] = created_at
            order_context["reason"] = reason
            return {
                "order_id": order_id,
                "version": submitted.version,
                "fill_event_id": f"{order_id}:atomic-close-fill",
            }

        return register_close_order

    def _close_reconciliation_result(self, order_context, error):
        order_id = order_context.get("order_id")
        return {
            "status": "reconciliation_required",
            "reason": f"平仓账户与订单原子提交失败，禁止重放：{error}",
            "order_id": order_id,
            "account_position_open": (
                self.trading_engine.paper_trader.position is not None
            ),
        }

    def close_position(self, exit_price, reason="manual"):
        """通过服务层手动平仓；共享SQLite时账户与平仓订单原子提交。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        trader = self.trading_engine.paper_trader
        if trader.position is None:
            return {"status": "rejected", "reason": "当前没有持仓"}
        if (
            isinstance(exit_price, bool)
            or not isinstance(exit_price, (int, float))
            or not math.isfinite(float(exit_price))
            or exit_price <= 0
        ):
            return {"status": "rejected", "reason": "平仓价格无效"}
        if not isinstance(reason, str) or not reason.strip():
            return {"status": "rejected", "reason": "平仓原因无效"}

        order_context = {}
        callback = None
        if trader.state_store is self.order_state_store:
            callback = self._make_close_order_callback(order_context)

        try:
            metadata = (
                callback(
                    symbol=trader.position.symbol,
                    side=trader.position.side,
                    quantity=trader.position.quantity,
                    exit_price=exit_price,
                    reason=reason,
                )
                if callback is not None
                else {}
            )
            trade = trader.close_position(
                exit_price,
                reason=reason,
                paper_order_id=metadata.get("order_id"),
                paper_order_version=metadata.get("version"),
                paper_order_event_id=metadata.get("fill_event_id"),
            )
        except RuntimeError as error:
            if order_context.get("order_id") is None:
                if callback is None:
                    raise
                active_orders = self.order_state_store.list_orders(
                    active_only=True, account_key=self.account_key
                )
                candidate_id = order_context.get("candidate_order_id")
                if candidate_id and any(item.order_id == candidate_id for item in active_orders):
                    return self._close_reconciliation_result(
                        {"order_id": candidate_id}, error
                    )
                return {
                    "status": "reconciliation_required",
                    "reason": f"已有未终结订单或平仓订单注册未完成，禁止重复平仓：{error}",
                    "blocking_order_ids": [item.order_id for item in active_orders],
                    "account_position_open": trader.position is not None,
                }
            return self._close_reconciliation_result(order_context, error)

        result = {"status": "closed", "trade": trade}
        if order_context.get("order_id") is not None:
            persisted = self.order_state_store.get_order_for_account(self.account_key, order_context["order_id"])
            if persisted is None or persisted.status != "FILLED":
                return self._close_reconciliation_result(
                    order_context,
                    "平仓完成但订单未达到FILLED终态",
                )
            result["order_id"] = order_context["order_id"]
        return result

    def emergency_close_position(self, *, reason, actor):
        """使用新鲜公开REST报价执行人工紧急模拟平仓；不连接真实账户。"""
        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error
        if not isinstance(actor, str) or not actor.strip() or len(actor.strip()) > 128:
            return {"status": "rejected", "reason": "操作员标识无效"}
        if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 256:
            return {"status": "rejected", "reason": "紧急平仓原因无效"}

        trader = self.trading_engine.paper_trader
        position = trader.position
        if position is None:
            return {"status": "rejected", "reason": "当前没有模拟持仓"}
        try:
            quote = self.price_source(position.symbol)
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"紧急平仓无法取得公开REST报价：{type(error).__name__}",
                "symbol": position.symbol,
                "position_unchanged": True,
                "mode": "paper_only",
            }
        if (
            not isinstance(quote, dict)
            or quote.get("status") != "success"
            or quote.get("symbol") != position.symbol
            or not _valid_positive_finite_number(quote.get("price"))
            or not validate_market_data(
                {"price": quote.get("price"), "timestamp": quote.get("timestamp")},
                max_delay=self.trading_engine.max_market_data_delay,
            )
        ):
            return {
                "status": "reconciliation_required",
                "reason": "紧急平仓报价无效、过期或交易对不匹配；未提交模拟平仓",
                "symbol": position.symbol,
                "position_unchanged": True,
                "mode": "paper_only",
            }

        audit_reason = f"emergency_close:{actor.strip()}:{reason.strip()}"
        try:
            result = self.close_position(
                float(quote["price"]),
                reason=audit_reason,
            )
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"紧急模拟平仓结果未知：{type(error).__name__}",
                "symbol": position.symbol,
                "position_unchanged": self.trading_engine.paper_trader.position is not None,
                "mode": "paper_only",
            }
        return {
            **result,
            "operator_id": actor.strip(),
            "source": "fresh_public_rest_quote",
            "quote_timestamp": quote["timestamp"],
            "reference_price": float(quote["price"]),
            "mode": "paper_only",
        }

    def update_price(self, symbol, price, timestamp):
        """先独立记录行情质量，再检查账户租约并处理模拟持仓。"""
        # Market-data observability must remain available even when account
        # writes are fenced because this process could not acquire the lease.
        if not self.market_data_monitor.check({
            "symbol": symbol,
            "price": price,
            "timestamp": timestamp,
        }):
            return {
                "status": "rejected",
                "reason": "行情重复、过期、无效或时间戳倒退",
            }

        lease_error = self._account_lease_guard()
        if lease_error is not None:
            return lease_error

        trader = self.trading_engine.paper_trader
        order_context = {}
        callback = (
            self._make_close_order_callback(order_context)
            if trader.state_store is self.order_state_store
            else None
        )
        try:
            result = self.trading_engine.update_price(
                symbol,
                price,
                timestamp,
                order_registered_callback=callback,
            )
        except RuntimeError as error:
            if order_context.get("order_id") is None:
                if callback is None:
                    raise
                active_orders = self.order_state_store.list_orders(
                    active_only=True, account_key=self.account_key
                )
                candidate_id = order_context.get("candidate_order_id")
                if candidate_id and any(item.order_id == candidate_id for item in active_orders):
                    return self._close_reconciliation_result(
                        {"order_id": candidate_id}, error
                    )
                return {
                    "status": "reconciliation_required",
                    "reason": f"已有未终结订单或平仓订单注册未完成，止损/止盈执行暂停：{error}",
                    "blocking_order_ids": [item.order_id for item in active_orders],
                    "account_position_open": trader.position is not None,
                }
            return self._close_reconciliation_result(order_context, error)

        if order_context.get("order_id") is not None:
            persisted = self.order_state_store.get_order_for_account(self.account_key, order_context["order_id"])
            if (
                not isinstance(result, dict)
                or result.get("status") != "closed"
                or persisted is None
                or persisted.status != "FILLED"
            ):
                return self._close_reconciliation_result(
                    order_context,
                    "平仓结果与订单终态不一致",
                )
            return {**result, "order_id": order_context["order_id"]}

        return result

    def handle_websocket_price(self, data):
        """处理WebSocket行情；异常跳变需通过REST独立报价确认。"""

        if not isinstance(data, dict):
            return {
                "status": "rejected",
                "reason": "WebSocket行情格式无效",
            }

        if (
            data.get("status") == "anomaly"
            or data.get("price_anomaly") is True
        ):
            symbol = data.get("symbol")

            if not isinstance(symbol, str) or not symbol.strip():
                return {
                    "status": "rejected",
                    "reason": "异常行情缺少有效交易对",
                }

            websocket_quote = {
                "price": data.get("price"),
                "timestamp": data.get("timestamp"),
            }
            if not validate_market_data(
                websocket_quote,
                max_delay=self.trading_engine.max_market_data_delay,
            ):
                return {
                    "status": "rejected",
                    "reason": "WebSocket异常行情无效或已过期",
                }

            try:
                confirmation = self.price_source(
                    symbol.strip().upper()
                )
            except Exception as error:
                return {
                    "status": "rejected",
                    "reason": f"REST异常行情确认调用失败：{error}",
                }

            if (
                not isinstance(confirmation, dict)
                or confirmation.get("status") != "success"
                or confirmation.get("symbol") != symbol.strip().upper()
                or not validate_market_data(
                    {
                        "price": confirmation.get("price"),
                        "timestamp": confirmation.get("timestamp"),
                    },
                    max_delay=self.trading_engine.max_market_data_delay,
                )
            ):
                return {
                    "status": "rejected",
                    "reason": "异常价格未能通过新鲜有效的REST行情确认",
                }

            websocket_timestamp = _timestamp_ms(
                data.get("timestamp")
            )
            confirmation_timestamp = _timestamp_ms(
                confirmation.get("timestamp")
            )
            if (
                websocket_timestamp is None
                or confirmation_timestamp is None
                or confirmation_timestamp < websocket_timestamp
            ):
                return {
                    "status": "rejected",
                    "reason": "REST确认行情早于WebSocket异常行情，拒绝使用旧报价",
                }

            try:
                still_anomalous = is_price_jump(
                    data.get("price"),
                    confirmation.get("price"),
                    0.01,
                )
            except ValueError:
                still_anomalous = True

            if still_anomalous:
                return {
                    "status": "rejected",
                    "reason": "WebSocket异常价格与REST报价不一致",
                }

            return self.update_price(
                confirmation.get("symbol"),
                confirmation.get("price"),
                confirmation.get("timestamp"),
            )

        if data.get("status") != "success":
            return {
                "status": "rejected",
                "reason": "WebSocket行情状态无效",
            }

        return self.update_price(
            data.get("symbol"),
            data.get("price"),
            data.get("timestamp"),
        )

    def monitor_open_position_once(self):
        """执行一次独立REST持仓保护检查；无持仓时不请求行情。"""
        trader = self.trading_engine.paper_trader
        position = trader.position
        if position is None:
            result = {"status": "ignored", "reason": "当前没有模拟持仓"}
            self._position_guard_last_result = result
            return result
        symbol = position.symbol
        try:
            quote = self.price_source(symbol)
        except Exception as error:
            result = {
                "status": "reconciliation_required",
                "reason": f"独立持仓监控REST请求失败：{type(error).__name__}",
                "symbol": symbol,
            }
            self._position_guard_last_result = result
            return result
        if (
            not isinstance(quote, dict)
            or quote.get("status") != "success"
            or quote.get("symbol") != symbol
            or not validate_market_data(
                {"price": quote.get("price"), "timestamp": quote.get("timestamp")},
                max_delay=self.trading_engine.max_market_data_delay,
            )
        ):
            result = {
                "status": "reconciliation_required",
                "reason": "独立持仓监控REST报价无效、过期或交易对不匹配",
                "symbol": symbol,
            }
            self._position_guard_last_result = result
            return result
        result = self.update_price(
            quote["symbol"], quote["price"], quote["timestamp"],
        )
        result = {**result, "source": "periodic_rest_position_guard", "symbol": symbol}
        self._position_guard_last_result = result
        return result

    def _position_guard_loop(self, interval_seconds):
        while not self._position_guard_stop.is_set():
            try:
                self.monitor_open_position_once()
            except Exception as error:
                self._position_guard_last_result = {
                    "status": "reconciliation_required",
                    "reason": f"独立持仓监控异常：{type(error).__name__}",
                }
            if self._position_guard_stop.wait(interval_seconds):
                break

    def start_position_guard(self, interval_seconds=5.0):
        """启动独立REST持仓保护线程；重复启动不会创建重复监控器。"""
        if (
            isinstance(interval_seconds, bool)
            or not isinstance(interval_seconds, (int, float))
            or not math.isfinite(float(interval_seconds))
            or not 1.0 <= float(interval_seconds) <= 300.0
        ):
            raise ValueError("interval_seconds必须在1到300秒之间")
        with self._position_guard_lock:
            if self._position_guard_closed:
                raise RuntimeError("模拟交易服务已关闭，不能重新启动持仓保护")
            if (
                self._position_guard_thread is not None
                and self._position_guard_thread.is_alive()
            ):
                return False
            self._position_guard_stop.clear()
            thread = threading.Thread(
                target=self._position_guard_loop,
                args=(float(interval_seconds),),
                name=f"paper-position-guard-{self.account_key}",
                daemon=True,
            )
            thread._paper_interval = float(interval_seconds)
            self._position_guard_thread = thread
            thread.start()
            return True

    def stop_position_guard(self, timeout=5.0):
        """停止独立持仓监控；返回线程是否已安全退出。"""
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(float(timeout))
            or not 0 <= float(timeout) <= 60
        ):
            raise ValueError("timeout必须在0到60秒之间")
        self._position_guard_stop.set()
        with self._position_guard_lock:
            thread = self._position_guard_thread
        if thread is None:
            return True
        if thread is threading.current_thread():
            return False
        thread.join(float(timeout))
        stopped = not thread.is_alive()
        if stopped:
            with self._position_guard_lock:
                if self._position_guard_thread is thread:
                    self._position_guard_thread = None
        return stopped

    def get_position_guard_status(self):
        """返回独立持仓保护线程的只读状态。"""
        with self._position_guard_lock:
            thread = self._position_guard_thread
            running = thread is not None and thread.is_alive()
        return {
            "mode": "paper_only",
            "running": running,
            "interval_seconds": None if not running else getattr(thread, "_paper_interval", None),
            "last_result": self._position_guard_last_result,
        }

    def handle_market_data_gap(self, data):
        """行情流断线/缺口时，用公开REST报价保护已有模拟持仓。

        只管理已经存在且交易对匹配的持仓；不因恢复行情而开新仓。
        REST失败、过期或重复报价均拒绝，等待下一次安全行情。
        """
        if not isinstance(data, dict):
            return {"status": "rejected", "reason": "行情缺口通知格式无效"}
        symbol = data.get("symbol")
        if not isinstance(symbol, str) or not symbol.strip():
            return {"status": "rejected", "reason": "行情缺口通知缺少交易对"}
        symbol = symbol.strip().upper()
        trader = self.trading_engine.paper_trader
        position = trader.position
        if position is None:
            return {"status": "ignored", "reason": "模拟账户当前没有持仓"}
        if getattr(position, "symbol", None) != symbol:
            return {"status": "ignored", "reason": "行情缺口与当前持仓交易对不匹配"}
        try:
            quote = self.price_source(symbol)
        except Exception as error:
            return {
                "status": "reconciliation_required",
                "reason": f"行情中断期间REST保护报价失败：{type(error).__name__}",
                "symbol": symbol,
            }
        if (
            not isinstance(quote, dict)
            or quote.get("status") != "success"
            or quote.get("symbol") != symbol
            or not validate_market_data(
                {"price": quote.get("price"), "timestamp": quote.get("timestamp")},
                max_delay=self.trading_engine.max_market_data_delay,
            )
        ):
            return {
                "status": "reconciliation_required",
                "reason": "行情中断期间REST保护报价无效或已过期",
                "symbol": symbol,
            }
        result = self.update_price(
            quote["symbol"], quote["price"], quote["timestamp"],
        )
        return {
            **result,
            "source": "public_rest_gap_protection",
            "symbol": symbol,
        }

    def create_websocket(
        self,
        symbols,
        anomaly_threshold_pct=0.03,
    ):
        """创建WebSocket客户端；调用方可在独立线程中启动client.start。"""

        return BinanceFuturesWebSocket(
            symbols=symbols,
            on_price=self.handle_websocket_price,
            on_gap=self.handle_market_data_gap,
            anomaly_threshold_pct=anomaly_threshold_pct,
        )


    def get_order_reconciliation_report(self):
        """只读核对活动订单、持久化intent与账户快照；不自动重放或修复。"""
        try:
            active_orders = self.order_state_store.list_orders(
                active_only=True, account_key=self.account_key
            )
        except Exception as error:
            return {
                "mode": "paper_only",
                "read_only": True,
                "account_key": self.account_key,
                "account_snapshot_version": None,
                "account_snapshot_status": "not_checked",
                "account_snapshot_error": None,
                "position_status": "unknown",
                "order_store_status": "unavailable",
                "order_store_error": type(error).__name__,
                "unresolved_count": None,
                "account_has_open_position": None,
                "items": [],
                "warning": (
                    "订单账本当前不可读取；账户持仓与未终结订单关系未知，"
                    "禁止新开仓、自动重放或自动修复，需恢复存储后人工核对。"
                ),
            }
        trader = self.trading_engine.paper_trader
        snapshot_status = "missing"
        snapshot_error = None
        try:
            persisted = self.order_state_store.load_account_snapshot(self.account_key)
            if persisted is not None:
                snapshot_status = "valid"
        except ValueError as error:
            # 快照解码/结构校验失败时不能退回可能过期的进程内状态。
            persisted = None
            snapshot_status = "corrupt"
            snapshot_error = type(error).__name__
        except Exception as error:
            # 存储暂时不可读与内容损坏分开标记，但两者都不能回退到内存状态。
            persisted = None
            snapshot_status = "unavailable"
            snapshot_error = type(error).__name__

        account_state = persisted["state"] if persisted is not None else None
        persisted_position = (
            account_state.get("position")
            if isinstance(account_state, dict)
            else None
        )
        if snapshot_status == "valid":
            position = persisted_position
        elif snapshot_status == "missing":
            position = trader.position
        else:
            position = None

        position_status = "unknown" if snapshot_status in {"corrupt", "unavailable"} else ("flat" if position is None else "valid")
        if isinstance(position, dict):
            raw_quantity = position.get("quantity")
            raw_close_filled = position.get("close_order_filled_quantity", 0)
            try:
                quantity_value = float(raw_quantity)
                close_filled_value = float(raw_close_filled)
                valid_position = (
                    not isinstance(raw_quantity, bool)
                    and not isinstance(raw_close_filled, bool)
                    and math.isfinite(quantity_value)
                    and quantity_value > 0
                    and math.isfinite(close_filled_value)
                    and close_filled_value >= 0
                )
            except (TypeError, ValueError, OverflowError):
                valid_position = False
            if not valid_position:
                position = None
                position_status = "corrupt"
        elif position is not None:
            try:
                quantity_value = float(position.quantity)
                close_filled_value = float(position.close_order_filled_quantity)
                valid_position = (
                    math.isfinite(quantity_value)
                    and quantity_value > 0
                    and math.isfinite(close_filled_value)
                    and close_filled_value >= 0
                )
            except (AttributeError, TypeError, ValueError, OverflowError):
                valid_position = False
            if not valid_position:
                position = None
                position_status = "corrupt"

        items = []

        for order in active_orders:
            intent_status = "missing"
            intent_type = None
            intent = None
            try:
                record = self.order_state_store.get_order_intent(
                    self.account_key, order.order_id
                )
                if record is not None:
                    intent = record["payload"]
                    intent_type = record["intent_type"]
                    if (
                        intent.get("symbol") != order.symbol
                        or not math.isclose(
                            float(intent.get("quantity", 0)),
                            order.quantity,
                            rel_tol=1e-9,
                            abs_tol=1e-12,
                        )
                    ):
                        intent_status = "order_mismatch"
                    else:
                        expected_side = (
                            ("BUY" if intent.get("side") == "long" else "SELL")
                            if intent_type == "OPEN"
                            else ("SELL" if intent.get("side") == "long" else "BUY")
                        )
                        intent_status = (
                            "valid" if order.side == expected_side else "order_mismatch"
                        )
            except (TypeError, ValueError, KeyError):
                intent_status = "corrupt"
            except Exception:
                intent_status = "unavailable"

            events = []
            event_chain_status = "valid"
            event_history_error = None
            try:
                events = self.order_state_store.list_events_for_account(
                    self.account_key, order.order_id
                )
            except ValueError as error:
                event_chain_status = "corrupt"
                event_history_error = type(error).__name__
            except Exception as error:
                event_chain_status = "unavailable"
                event_history_error = type(error).__name__

            expected_event_status = "NEW"
            if event_chain_status == "valid":
                if not events:
                    if order.version != 0 or order.status != "NEW":
                        event_chain_status = "missing"
                else:
                    for event in events:
                        if event["from_status"] != expected_event_status:
                            event_chain_status = "corrupt"
                            break
                        expected_event_status = event["to_status"]
                    if event_chain_status == "valid" and (
                        expected_event_status != order.status
                        or len(events) != order.version
                    ):
                        event_chain_status = "incomplete"

            position_matches = (
                None
                if position_status in {"unknown", "corrupt"}
                or intent_status in {"corrupt", "unavailable"}
                else False
            )
            position_identity_matches = None
            position_fill_quantity_matches = None
            if isinstance(position, dict):
                if intent_status == "valid" and intent_type == "OPEN":
                    position_fill_quantity_matches = (
                        math.isclose(float(position.get("quantity", 0)), order.filled_quantity, rel_tol=1e-9, abs_tol=1e-12)
                        or (
                            order.status == "SUBMITTED"
                            and math.isclose(order.filled_quantity, 0.0, abs_tol=1e-12)
                            and math.isclose(float(position.get("quantity", 0)), order.quantity, rel_tol=1e-9, abs_tol=1e-12)
                        )
                    )
                    position_matches = (
                        position.get("entry_order_id") == order.order_id
                        and position.get("symbol") == order.symbol
                        and position.get("side") == intent.get("side")
                        and position_fill_quantity_matches
                    )
                    position_identity_matches = bool(position_matches and position.get("position_id"))
                elif intent_status == "valid" and intent_type == "CLOSE":
                    position_identity_matches = position.get("position_id") == intent.get("position_identity")
                    position_fill_quantity_matches = math.isclose(
                        float(position.get("close_order_filled_quantity", 0)),
                        order.filled_quantity, rel_tol=1e-9, abs_tol=1e-12,
                    )
                    position_matches = bool(
                        position_identity_matches
                        and position.get("close_order_id") == order.order_id
                        and position_fill_quantity_matches
                    )
            elif position is not None:
                if intent_status == "valid" and intent_type == "OPEN":
                    position_fill_quantity_matches = (
                        math.isclose(position.quantity, order.filled_quantity, rel_tol=1e-9, abs_tol=1e-12)
                        or (
                            order.status == "SUBMITTED"
                            and math.isclose(order.filled_quantity, 0.0, abs_tol=1e-12)
                            and math.isclose(position.quantity, order.quantity, rel_tol=1e-9, abs_tol=1e-12)
                        )
                    )
                    position_matches = (
                        position.entry_order_id == order.order_id
                        and position.symbol == order.symbol
                        and position.side == intent.get("side")
                        and position_fill_quantity_matches
                    )
                    position_identity_matches = bool(position_matches and position.position_id)
                elif intent_status == "valid" and intent_type == "CLOSE":
                    position_identity_matches = position.position_id == intent.get("position_identity")
                    position_fill_quantity_matches = math.isclose(
                        position.close_order_filled_quantity,
                        order.filled_quantity, rel_tol=1e-9, abs_tol=1e-12,
                    )
                    position_matches = bool(
                        position_identity_matches
                        and position.close_order_id == order.order_id
                        and position_fill_quantity_matches
                    )
                elif intent_status == "missing":
                    expected_side = "long" if order.side == "BUY" else "short"
                    position_matches = bool(
                        position.symbol == order.symbol
                        and position.side == expected_side
                        and math.isclose(
                            position.quantity,
                            order.quantity,
                            rel_tol=1e-9,
                            abs_tol=1e-12,
                        )
                    )

            items.append({
                "order_id": order.order_id,
                "symbol": order.symbol,
                "side": order.side,
                "status": order.status,
                "quantity": order.quantity,
                "filled_quantity": order.filled_quantity,
                "remaining_quantity": order.remaining_quantity,
                "version": order.version,
                "intent_status": intent_status,
                "intent_type": intent_type,
                "event_history_count": len(events),
                "event_history_status": event_chain_status,
                "event_history_error": event_history_error,
                "latest_event": events[-1] if events else None,
                "account_position_matches_order": position_matches,
                "position_identity_matches": position_identity_matches,
                "position_fill_quantity_matches": position_fill_quantity_matches,
                "recovery_action": "manual_reconciliation_required",
                "automatic_replay_allowed": False,
            })

        return {
            "mode": "paper_only",
            "read_only": True,
            "account_key": self.account_key,
            "account_snapshot_version": (
                persisted["version"] if persisted is not None else None
            ),
            "account_snapshot_status": snapshot_status,
            "account_snapshot_error": snapshot_error,
            "position_status": position_status,
            "order_store_status": "valid",
            "order_store_error": None,
            "unresolved_count": len(items),
            "account_has_open_position": (
                None if snapshot_status in {"corrupt", "unavailable"} or position_status == "corrupt" else position is not None
            ),
            "items": items,
            "warning": (
                "报告按当前账户快照、订单和intent提供核对线索；"
                "所有未终结订单仍须人工核对，禁止自动重放或自动改写账本。"
            ),
        }
