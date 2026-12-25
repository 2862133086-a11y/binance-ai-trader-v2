"""将PaperTradingRuntime与FastAPI控制面绑定的单进程入口。"""

import logging
import os
import threading
import time

import uvicorn

from backend.security.redaction import install_secret_redaction

from backend.api.app import (
    create_app, normalize_key_ring, normalize_operator_keys,
)
from backend.api.rate_limit import InMemoryTokenBucketRateLimiter
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
)
from backend.strategy.registry import StrategyRegistry
from backend.strategy.research_queue import StrategyResearchQueue
from backend.market_data.alpaca_stocks import AlpacaStockDataProvider
from backend.trading.paper_runtime import (
    PaperRuntimeConfig, PaperTradingRuntime, runtime_exit_code,
)

LOGGER = logging.getLogger("backend.api.server")


def _individual_admin_policy(value):
    """Parse a fail-closed production policy toggle."""
    if not isinstance(value, str) or value.strip().lower() not in {"true", "false"}:
        raise ValueError("PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS必须明确设置为true或false")
    return value.strip().lower() == "true"


def _safe_runtime_result(result):
    """Strip internal exception strings before returning runtime state to API clients."""
    if not isinstance(result, dict):
        return {"status": "runtime_error", "mode": "paper_only", "error_code": "InvalidRuntimeResult"}
    safe = dict(result)
    for field in ("background_error", "runtime_error"):
        detail = safe.pop(field, None)
        if detail:
            safe[f"{field}_code"] = "RuntimeError"
    return safe


def _runtime_error_status(error_code, active_strategy):
    """Return a non-sensitive public status; never serialize exception text."""
    if not isinstance(error_code, str) or not error_code.isascii() or not error_code.isidentifier():
        error_code = "RuntimeError"
    return {
        "status": "runtime_error",
        "mode": "paper_only",
        "error_code": error_code,
        "active_strategy": active_strategy,
    }



def main():
    install_secret_redaction()
    try:
        api_keys = normalize_key_ring(
            os.getenv("PAPER_API_KEYS"),
            os.getenv("PAPER_API_KEY"),
            "PAPER_API_KEYS",
        )
        admin_keys = normalize_key_ring(
            os.getenv("PAPER_ADMIN_KEYS"),
            os.getenv("PAPER_ADMIN_KEY"),
            "PAPER_ADMIN_KEYS",
        )
    except ValueError as error:
        raise SystemExit(f"API密钥配置无效：{error}") from None
    if not api_keys:
        raise SystemExit("启动API前必须配置PAPER_API_KEYS，或旧版单密钥变量")
    if any(left == right for left in api_keys for right in admin_keys):
        raise SystemExit("只读API密钥与管理员密钥必须不同")
    try:
        operator_keys = normalize_operator_keys(
            os.getenv("PAPER_ALERT_OPERATOR_KEYS")
        )
        admin_operator_keys = normalize_operator_keys(
            os.getenv("PAPER_ADMIN_OPERATOR_KEYS")
        )
        all_operator_maps = [
            item for item in (operator_keys, admin_operator_keys)
            if item is not None
        ]
        for mapping in all_operator_maps:
            if any(
                operator_secret == read_key
                for operator_secret in mapping.values()
                for read_key in api_keys
            ) or any(
                operator_secret == admin_key
                for operator_secret in mapping.values()
                for admin_key in admin_keys
            ):
                raise ValueError("操作员密钥必须与只读/共享管理员密钥不同")
        if operator_keys and admin_operator_keys and any(
            alert_secret == admin_secret
            for alert_secret in operator_keys.values()
            for admin_secret in admin_operator_keys.values()
        ):
            raise ValueError("告警与管理员操作员必须使用不同密钥")
    except ValueError as error:
        raise SystemExit(f"操作员密钥配置无效：{error}") from None
    if not admin_keys and not admin_operator_keys:
        raise SystemExit(
            "启动API前必须配置PAPER_ADMIN_KEYS或PAPER_ADMIN_OPERATOR_KEYS"
        )
    try:
        require_individual_admin = _individual_admin_policy(
            os.getenv("PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS", "false")
        )
    except ValueError as error:
        raise SystemExit(str(error)) from None
    if require_individual_admin and (not admin_operator_keys or admin_keys):
        raise SystemExit(
            "当前部署要求独立管理员身份：只配置PAPER_ADMIN_OPERATOR_KEYS，禁止共享管理员密钥"
        )

    try:
        rate_limit_requests = int(
            os.getenv("PAPER_API_RATE_LIMIT_REQUESTS", "120")
        )
        rate_limit_window = float(
            os.getenv("PAPER_API_RATE_LIMIT_WINDOW_SECONDS", "60")
        )
        rate_limit_max_clients = int(
            os.getenv("PAPER_API_RATE_LIMIT_MAX_CLIENTS", "10000")
        )
        InMemoryTokenBucketRateLimiter(
            requests_per_window=rate_limit_requests,
            window_seconds=rate_limit_window,
            max_clients=rate_limit_max_clients,
        )
    except (TypeError, ValueError) as error:
        raise SystemExit(f"API限流配置无效：{error}") from None

    config = PaperRuntimeConfig.from_env()
    runtime = PaperTradingRuntime(config)
    runtime_result = {}
    runtime_error = {}

    def run_runtime():
        try:
            runtime_result.update(runtime.run())
        except Exception as error:
            # Keep exception details in the redacted server log only; the
            # authenticated status API must never echo exception text that may
            # contain request URLs, credentials, or provider response bodies.
            LOGGER.exception("Paper runtime线程异常")
            runtime_error["error_code"] = type(error).__name__

    runtime_thread = threading.Thread(
        target=run_runtime,
        name="paper-runtime",
        daemon=False,
    )

    def status_provider():
        if runtime_error:
            return _runtime_error_status(
                runtime_error["error_code"], runtime.active_strategy
            )
        if runtime_result:
            return _safe_runtime_result(runtime_result)
        return runtime.status_snapshot()

    hosts = [
        item.strip()
        for item in os.getenv("API_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
        if item.strip()
    ]
    origins = [
        item.strip()
        for item in os.getenv("API_CORS_ORIGINS", "").split(",")
        if item.strip()
    ]
    funding_history_store = FundingArbitrageHistoryStore(
        os.getenv(
            "FUNDING_RESEARCH_DB_PATH",
            "data/funding_arbitrage_history.sqlite3",
        ),
        shared_group_access=os.getenv(
            "FUNDING_RESEARCH_SHARED_GROUP_ACCESS", ""
        ).strip().lower() in {"1", "true", "yes", "on"},
    )
    try:
        # The API control plane may inspect candidate versions and datasets for
        # human research approval, but it must not hold strategy-promotion keys.
        strategy_registry = StrategyRegistry(
            os.getenv(
                "PAPER_STRATEGY_REGISTRY_DB_PATH",
                "data/strategy_registry.sqlite3",
            ),
            approver_keys={},
        )
        research_queue = StrategyResearchQueue(
            os.getenv(
                "PAPER_STRATEGY_RESEARCH_QUEUE_DB_PATH",
                "data/strategy_research_queue.sqlite3",
            )
        )
        research_dataset_store = SynchronizedFundingDatasetStore(
            os.getenv(
                "PAPER_FUNDING_DATASET_DB_PATH",
                "data/funding_datasets.sqlite3",
            )
        )
        alpaca_key = os.getenv("ALPACA_API_KEY", "").strip()
        alpaca_secret = os.getenv("ALPACA_SECRET_KEY", "").strip()
        equity_provider = None
        if bool(alpaca_key) != bool(alpaca_secret):
            raise ValueError("美股行情必须同时配置ALPACA_API_KEY和ALPACA_SECRET_KEY")
        if alpaca_key and alpaca_secret:
            equity_provider = AlpacaStockDataProvider(
                alpaca_key,
                alpaca_secret,
                feed=os.getenv("ALPACA_STOCK_FEED", "iex").strip().lower(),
            )
        application = create_app(
            service=runtime.service,
            runtime_status_provider=status_provider,
            api_keys=api_keys,
            admin_keys=admin_keys,
            operator_keys=operator_keys,
            admin_operator_keys=admin_operator_keys,
            funding_history_store=funding_history_store,
            research_queue=research_queue,
            strategy_registry=strategy_registry,
            research_dataset_store=research_dataset_store,
            equity_market_data_provider=equity_provider,
            allowed_hosts=hosts,
            cors_origins=origins,
            rate_limit_requests_per_window=rate_limit_requests,
            rate_limit_window_seconds=rate_limit_window,
            rate_limit_max_clients=rate_limit_max_clients,
        )
    except Exception:
        try:
            if not runtime.shutdown_before_start():
                raise RuntimeError("API构建失败后模拟运行器资源未能安全释放")
        finally:
            funding_history_store.close()
        raise

    watchdog_stop = threading.Event()
    server = None

    def stop_api_if_runtime_exits():
        while not watchdog_stop.wait(1.0):
            if (
                server is not None
                and not runtime_thread.is_alive()
                and not runtime.stop_event.is_set()
            ):
                server.should_exit = True
                return

    watchdog = threading.Thread(
        target=stop_api_if_runtime_exits,
        name="paper-runtime-watchdog",
        daemon=True,
    )
    try:
        # Server configuration is validated before the paper runtime starts.
        server = uvicorn.Server(uvicorn.Config(
            application,
            host=os.getenv("API_HOST", "127.0.0.1"),
            port=int(os.getenv("API_PORT", "8000")),
            workers=1,
            reload=False,
            log_level=os.getenv("API_LOG_LEVEL", "info"),
        ))
        runtime_thread.start()
        watchdog.start()
        server.run()
    finally:
        watchdog_stop.set()
        runtime.stop_event.set()
        if runtime_thread.ident is None:
            try:
                clean = runtime.shutdown_before_start()
            finally:
                funding_history_store.close()
            if not clean:
                raise SystemExit("API启动失败后模拟运行器资源未能安全释放")
        else:
            runtime_thread.join(timeout=15)
            funding_history_store.close()
            if runtime_thread.is_alive():
                raise SystemExit("PaperTradingRuntime未能在15秒内正常停止")
    if runtime_error:
        return 1
    return runtime_exit_code(runtime_result)


if __name__ == "__main__":
    raise SystemExit(main())
