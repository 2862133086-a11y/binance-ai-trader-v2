"""显式启用的普通模拟交易运行入口。

默认不启动、不自动开仓。运行时必须同时显式设置 PAPER_RUNTIME_ENABLED=true；
只有再设置 PAPER_RUNTIME_EXECUTE=true 才会调用策略模拟执行路径。
仅使用公开行情、SQLite纸面账本和模拟成交，不存在真实下单客户端。
"""
from __future__ import annotations

import copy
import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from backend.market_data.binance_depth_websocket import BinanceFuturesDepthWebSocket
from backend.market_data.latency_metrics import LatencyMetrics
from backend.security.redaction import install_secret_redaction
from backend.security.runtime_mode import enforce_paper_only_mode
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.strategy.registry import StrategyRegistry
from backend.trading.paper_trading_service import PaperTradingService


LOGGER = logging.getLogger("backend.trading.paper_runtime")
_MAJOR_SYMBOLS = frozenset({"BTCUSDT", "ETHUSDT"})
_ALLOWED_INTERVALS = frozenset({"5m", "15m", "1h"})
_INTERVAL_MS = {
    "5m": 300_000, "15m": 900_000, "1h": 3_600_000,
    "4h": 14_400_000, "1d": 86_400_000,
}
_DEFAULT_CONFIRMATIONS = {
    "5m": ("15m", "1h"),
    "15m": ("1h", "4h"),
    "1h": ("4h", "1d"),
}


def _env_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name}必须明确设置为true或false")


def _positive_int(environ: Mapping[str, str], name: str, default: int, minimum: int, maximum: int) -> int:
    raw = environ.get(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"{name}必须是整数") from error
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise ValueError(f"{name}必须在{minimum}到{maximum}之间")
    return value


@dataclass(frozen=True)
class PaperRuntimeConfig:
    symbols: tuple[str, ...]
    interval: str = "5m"
    scan_interval_seconds: int = 300
    position_guard_seconds: int = 5
    database_path: str = "data/paper_orders.sqlite3"
    account_key: str = "paper-main"
    execute: bool = False
    confirmation_intervals: tuple[str, ...] = ()
    strategy_registry_path: str | None = None
    strategy_id: str | None = None

    def __post_init__(self):
        if (
            not isinstance(self.symbols, tuple)
            or not self.symbols
            or len(self.symbols) > 20
            or any(
                not isinstance(symbol, str)
                or not symbol
                or symbol != symbol.strip().upper()
                or not symbol.isalnum()
                or len(symbol) > 30
                for symbol in self.symbols
            )
            or len(set(self.symbols)) != len(self.symbols)
        ):
            raise ValueError("symbols必须是1到20个唯一、规范化的交易对元组")
        if self.interval not in _ALLOWED_INTERVALS:
            raise ValueError("interval仅支持5m、15m或1h")
        if (
            isinstance(self.scan_interval_seconds, bool)
            or not isinstance(self.scan_interval_seconds, int)
            or not 60 <= self.scan_interval_seconds <= 3600
        ):
            raise ValueError("scan_interval_seconds必须在60到3600之间")
        if (
            isinstance(self.position_guard_seconds, bool)
            or not isinstance(self.position_guard_seconds, int)
            or not 1 <= self.position_guard_seconds <= 300
        ):
            raise ValueError("position_guard_seconds必须在1到300之间")
        if not isinstance(self.database_path, str) or not self.database_path.strip():
            raise ValueError("database_path不能为空")
        if (
            not isinstance(self.account_key, str)
            or not self.account_key.strip()
            or len(self.account_key) > 128
        ):
            raise ValueError("account_key无效")
        if not isinstance(self.execute, bool):
            raise ValueError("execute必须是布尔值")
        if (
            not isinstance(self.confirmation_intervals, tuple)
            or len(set(self.confirmation_intervals)) != len(self.confirmation_intervals)
            or any(
                interval not in _INTERVAL_MS
                or _INTERVAL_MS[interval] <= _INTERVAL_MS[self.interval]
                for interval in self.confirmation_intervals
            )
        ):
            raise ValueError("confirmation_intervals必须是唯一且高于基础周期的受支持周期")
        if (self.strategy_registry_path is None) != (self.strategy_id is None):
            raise ValueError("strategy_registry_path与strategy_id必须同时配置")
        if self.strategy_registry_path is not None:
            if not isinstance(self.strategy_registry_path, str) or not self.strategy_registry_path.strip():
                raise ValueError("strategy_registry_path不能为空")
            if (
                not isinstance(self.strategy_id, str)
                or not self.strategy_id
                or not self.strategy_id.replace("_", "").replace("-", "").isalnum()
                or self.strategy_id.lower() != self.strategy_id
            ):
                raise ValueError("strategy_id格式无效")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "PaperRuntimeConfig":
        values = os.environ if environ is None else environ
        if not _env_bool(values, "PAPER_RUNTIME_ENABLED", False):
            raise RuntimeError(
                "模拟运行入口默认关闭；显式设置PAPER_RUNTIME_ENABLED=true后才能启动"
            )
        if _env_bool(values, "LIVE_TRADING_ENABLED", False):
            raise RuntimeError("当前运行入口禁止启用LIVE_TRADING_ENABLED")
        mode = values.get("TRADING_MODE", "paper")
        if not isinstance(mode, str) or mode.strip().lower() != "paper":
            raise RuntimeError("当前运行入口只允许TRADING_MODE=paper")

        raw_symbols = values.get("PAPER_RUNTIME_SYMBOLS", "")
        symbols: list[str] = []
        for raw in raw_symbols.split(","):
            symbol = raw.strip().upper()
            if not symbol:
                continue
            if not symbol.isalnum() or len(symbol) > 30:
                raise ValueError(f"无效交易对：{raw!r}")
            if symbol not in symbols:
                symbols.append(symbol)
        if not symbols:
            raise ValueError("必须通过PAPER_RUNTIME_SYMBOLS显式配置至少一个交易对")
        if len(symbols) > 20:
            raise ValueError("单个模拟运行实例最多监控20个交易对")

        interval = values.get("PAPER_RUNTIME_KLINE_INTERVAL", "5m").strip()
        if interval not in _ALLOWED_INTERVALS:
            raise ValueError("PAPER_RUNTIME_KLINE_INTERVAL仅支持5m、15m或1h")

        database_path = values.get(
            "PAPER_ORDER_DB_PATH", "data/paper_orders.sqlite3"
        ).strip()
        account_key = values.get("PAPER_ACCOUNT_KEY", "paper-main").strip()
        if not database_path:
            raise ValueError("PAPER_ORDER_DB_PATH不能为空")
        if not account_key or len(account_key) > 128:
            raise ValueError("PAPER_ACCOUNT_KEY无效")

        return cls(
            symbols=tuple(symbols),
            interval=interval,
            scan_interval_seconds=_positive_int(
                values, "PAPER_RUNTIME_SCAN_INTERVAL_SECONDS", 300, 60, 3600
            ),
            position_guard_seconds=_positive_int(
                values, "PAPER_RUNTIME_POSITION_GUARD_SECONDS", 5, 1, 300
            ),
            database_path=str(Path(database_path).expanduser()),
            account_key=account_key,
            execute=_env_bool(values, "PAPER_RUNTIME_EXECUTE", False),
            confirmation_intervals=tuple(
                item.strip()
                for item in values.get(
                    "PAPER_RUNTIME_CONFIRMATION_INTERVALS",
                    ",".join(_DEFAULT_CONFIRMATIONS[interval]),
                ).split(",")
                if item.strip()
            ),
            strategy_registry_path=(
                str(Path(values["PAPER_STRATEGY_REGISTRY_PATH"]).expanduser())
                if values.get("PAPER_STRATEGY_REGISTRY_PATH", "").strip()
                else None
            ),
            strategy_id=(
                values.get("PAPER_STRATEGY_ID", "").strip() or None
            ),
        )


class PaperTradingRuntime:
    """生命周期受控的单账户模拟运行器；任何未决账本状态均停止新扫描。"""

    def __init__(
        self,
        config: PaperRuntimeConfig,
        *,
        service=None,
        depth_websocket=None,
        ticker_websocket=None,
        latency_metrics: LatencyMetrics | None = None,
        stop_event: threading.Event | None = None,
        logger: logging.Logger | None = None,
    ):
        if not isinstance(config, PaperRuntimeConfig):
            raise ValueError("config必须是PaperRuntimeConfig")
        self.config = config
        self.stop_event = stop_event or threading.Event()
        self.logger = logger or LOGGER
        if latency_metrics is not None and not isinstance(latency_metrics, LatencyMetrics):
            raise ValueError("latency_metrics必须是LatencyMetrics实例")
        self.latency_metrics = latency_metrics or LatencyMetrics()

        self.depth_websocket = depth_websocket or BinanceFuturesDepthWebSocket(
            list(config.symbols)
        )
        # One runtime-owned collector receives both ticker and synchronized depth events.
        self.depth_websocket.latency_metrics = self.latency_metrics
        if service is None:
            store = PaperOrderStateStore(config.database_path)
            service = PaperTradingService(
                order_state_store=store,
                account_key=config.account_key,
                require_account_lease=True,
                account_lease_acquire_timeout_seconds=65.0,
                depth_websocket=self.depth_websocket,
                confirmation_intervals=config.confirmation_intervals,
                require_unified_portfolio_ledger=True,
            )
        self.service = service
        if isinstance(self.service, PaperTradingService):
            # Every production runtime must fail closed unless the unified ledger
            # is explicitly wired; injected service instances cannot bypass this.
            self.service.require_unified_portfolio_ledger = True
        try:
            self.active_strategy = None
            if config.strategy_id is not None:
                registry = StrategyRegistry(config.strategy_registry_path)
                active = registry.get_active(config.strategy_id)
                if active is None:
                    raise RuntimeError("指定策略没有已人工激活的版本，运行器拒绝启动")
                engine = getattr(self.service, "trading_engine", None)
                apply_parameters = getattr(engine, "apply_strategy_parameters", None)
                if not callable(apply_parameters):
                    raise RuntimeError("模拟交易引擎不支持受控策略参数加载")
                applied = apply_parameters(active["config"])
                if applied.get("status") != "applied":
                    raise RuntimeError("已批准策略参数加载失败")
                self.active_strategy = {
                    "strategy_id": config.strategy_id,
                    "version": active["version"],
                    "config_sha256": active["config_sha256"],
                }
            if getattr(self.service, "depth_websocket", self.depth_websocket) is not self.depth_websocket:
                raise ValueError("PaperTradingService必须使用运行器持有的实时深度WebSocket")
            self.depth_websocket.on_gap = self.service.handle_market_data_gap
            self.ticker_websocket = ticker_websocket or self.service.create_websocket(
                list(config.symbols)
            )
            self.ticker_websocket.latency_metrics = self.latency_metrics

        except Exception:
            try:
                self.depth_websocket.stop()
            except Exception:
                self.logger.exception("运行器初始化失败后停止depth WebSocket失败")
            close_service = getattr(self.service, "close", None)
            if callable(close_service):
                try:
                    close_service()
                except Exception:
                    self.logger.exception("运行器初始化失败后释放模拟账户资源失败")
            raise
        self._threads: list[threading.Thread] = []
        self._background_error: str | None = None
        self._status_lock = threading.RLock()
        self._runtime_status = "starting"
        self._run_started = False
        self._cycles = 0
        self._scanned_symbol_count = 0
        self._last_scan_at_ms = None
        self._last_scan_results: list[dict] = []

    def status_snapshot(self) -> dict:
        """返回可供API轮询的线程安全运行快照，不暴露可变内部对象。"""
        with self._status_lock:
            return {
                "status": self._runtime_status,
                "mode": "paper_only",
                "account_key": self.config.account_key,
                "execute_enabled": self.config.execute,
                "active_strategy": copy.deepcopy(self.active_strategy),
                "cycles": self._cycles,
                "scanned_symbol_count": self._scanned_symbol_count,
                "last_scan_at_ms": self._last_scan_at_ms,
                "results": copy.deepcopy(self._last_scan_results),
                "latency": self.latency_metrics.snapshot(),
            }

    def _run_background(self, name: str, target) -> None:
        try:
            target()
            if not self.stop_event.is_set():
                self._background_error = f"{name}:unexpected_exit"
                self.logger.error("后台行情线程意外退出，停止策略调度：%s", name)
                self.stop_event.set()
        except Exception as error:  # pragma: no cover - guarded by lifecycle tests
            self._background_error = f"{name}:{type(error).__name__}"
            self.logger.exception("模拟运行后台行情线程异常，停止策略调度")
            self.stop_event.set()

    def _start_background(self, name: str, target) -> None:
        thread = threading.Thread(
            target=self._run_background,
            args=(name, target),
            name=f"paper-runtime-{name}",
            daemon=True,
        )
        thread.start()
        self._threads.append(thread)

    def _scan_once(self) -> list[dict]:
        results = []
        for symbol in self.config.symbols:
            if self.stop_event.is_set():
                break
            result = self.service.evaluate_symbol(
                symbol=symbol,
                interval=self.config.interval,
                limit=100,
                is_altcoin=symbol not in _MAJOR_SYMBOLS,
                execute=self.config.execute,
            )
            if not isinstance(result, dict):
                result = {
                    "status": "error",
                    "symbol": symbol,
                    "reason": "策略服务返回格式无效",
                }
            results.append(result)
            self.logger.info(
                "模拟策略扫描 symbol=%s status=%s decision=%s",
                symbol,
                result.get("status"),
                result.get("decision"),
            )
            if result.get("status") == "reconciliation_required":
                self.logger.error("账户需要人工对账，停止本轮及后续策略扫描")
                self.stop_event.set()
                break
        with self._status_lock:
            self._last_scan_results = copy.deepcopy(results)
            self._last_scan_at_ms = int(time.time() * 1000)
        return results

    def _shutdown(self) -> bool:
        # Stop producers first, then wait for their callbacks to finish while
        # the position guard and account lease are still active.
        try:
            self.ticker_websocket.stop()
        except Exception:
            self.logger.exception("停止ticker WebSocket失败")
        try:
            self.depth_websocket.stop()
        except Exception:
            self.logger.exception("停止depth WebSocket失败")

        for thread in self._threads:
            thread.join(timeout=10.0)
        if any(thread.is_alive() for thread in self._threads):
            self.logger.critical(
                "行情线程未能安全退出；保留账户租约，不释放账户写权限"
            )
            return False

        try:
            self.service.close()
        except Exception:
            self.logger.exception("关闭模拟交易服务失败")
            return False
        return True

    def shutdown_before_start(self) -> bool:
        """在run线程尚未启动时释放WebSocket与账户租约资源。"""
        with self._status_lock:
            if self._run_started or self._threads:
                raise RuntimeError("运行器已启动，不能使用启动前关闭路径")
            self._run_started = True
            self.stop_event.set()
        clean = self._shutdown()
        with self._status_lock:
            self._runtime_status = "stopped" if clean else "shutdown_blocked"
        return clean

    def run(self, *, max_cycles: int | None = None) -> dict:
        if max_cycles is not None and (
            isinstance(max_cycles, bool) or not isinstance(max_cycles, int) or max_cycles <= 0
        ):
            raise ValueError("max_cycles必须是正整数或None")

        cycles = 0
        scanned_symbol_count = 0
        last_cycle_results: list[dict] = []
        with self._status_lock:
            if self._run_started:
                raise RuntimeError("PaperTradingRuntime只能启动或关闭一次")
            self._run_started = True
            self._runtime_status = "starting"
        initial_status = None
        run_error = None
        try:
            enforce_paper_only_mode()
            readiness = self.service.get_execution_readiness()
            if readiness.get("status") != "ready":
                initial_status = {
                    "status": "reconciliation_required",
                    "reason": readiness.get("reason", "账户尚未通过执行就绪检查"),
                }
            else:
                with self._status_lock:
                    self._runtime_status = "running"
                self.service.start_position_guard(
                    interval_seconds=float(self.config.position_guard_seconds)
                )
                self._start_background("depth", self.depth_websocket.run_forever)
                self._start_background("ticker", self.ticker_websocket.start)

                while not self.stop_event.is_set():
                    if self._background_error is not None:
                        break
                    last_cycle_results = self._scan_once()
                    scanned_symbol_count += len(last_cycle_results)
                    cycles += 1
                    with self._status_lock:
                        self._cycles = cycles
                        self._scanned_symbol_count = scanned_symbol_count
                    if max_cycles is not None and cycles >= max_cycles:
                        break
                    self.stop_event.wait(self.config.scan_interval_seconds)
        except KeyboardInterrupt:
            self.logger.info("收到键盘停止信号，开始安全关闭")
        except Exception as error:
            run_error = type(error).__name__
            self.logger.exception("模拟运行异常，停止调度并执行安全关闭")
        finally:
            self.stop_event.set()
            clean = self._shutdown()

        if initial_status is not None:
            with self._status_lock:
                self._runtime_status = initial_status["status"]
            return {
                **initial_status,
                "shutdown_clean": clean,
            }
        status = "stopped" if clean and self._background_error is None and run_error is None else "shutdown_blocked"
        if self._background_error is not None:
            status = "background_error"
        elif run_error is not None and clean:
            status = "runtime_error"
        with self._status_lock:
            self._runtime_status = status
        health_getter = getattr(self.service, "get_market_data_health", None)
        market_data_health = (
            health_getter() if callable(health_getter) else None
        )
        return {
            "status": status,
            "cycles": cycles,
            "results": last_cycle_results,
            "market_data_health": market_data_health,
            "latency": self.latency_metrics.snapshot(),
            "scanned_symbol_count": scanned_symbol_count,
            "execute_enabled": self.config.execute,
            "mode": "paper_only",
            "account_key": self.config.account_key,
            "active_strategy": self.active_strategy,
            "shutdown_clean": clean,
            "background_error": self._background_error,
            "runtime_error": run_error,
        }


def runtime_exit_code(result: dict) -> int:
    """Map runtime outcome to a supervisor-friendly process exit code."""
    if not isinstance(result, dict) or result.get("shutdown_clean") is not True:
        return 1
    if result.get("status") in {"stopped", "reconciliation_required"}:
        return 0
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    del argv  # Reserved for future CLI flags; configuration is environment-only.
    install_secret_redaction()
    try:
        enforce_paper_only_mode()
        config = PaperRuntimeConfig.from_env()
        runtime = PaperTradingRuntime(config)
    except Exception as error:
        LOGGER.error("模拟运行入口启动失败：%s", error)
        return 2

    stop_event = runtime.stop_event
    previous_handlers = {}

    def request_stop(signum, _frame):
        LOGGER.info("收到停止信号 %s", signum)
        stop_event.set()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_stop)

    try:
        result = runtime.run()
        LOGGER.info("模拟运行结束：%s", result.get("status"))
        return runtime_exit_code(result)
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    raise SystemExit(main())
