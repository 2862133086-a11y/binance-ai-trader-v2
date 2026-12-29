"""将PaperTradingRuntime与FastAPI控制面绑定的单进程入口。"""

import logging
import os
import threading
import time
from urllib.parse import urlsplit
from ipaddress import ip_address

import uvicorn

from backend.security.redaction import install_secret_redaction

from backend.api.app import create_app
from backend.api.auth import AuthManager
from backend.api.rate_limit import InMemoryTokenBucketRateLimiter
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.alert_audit_log import SQLiteAlertAuditLog
from backend.market_data.synchronized_funding_dataset import (
    SynchronizedFundingDatasetStore,
)
from backend.strategy.registry import StrategyRegistry
from backend.strategy.research_queue import StrategyResearchQueue
from backend.market_data.alpaca_stocks import AlpacaStockDataProvider
from backend.trading.paper_runtime import (
    PaperRuntimeConfig, PaperTradingRuntime, runtime_exit_code,
)
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger

LOGGER = logging.getLogger("backend.api.server")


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
        password_hash = os.getenv("AUTH_PASSWORD_HASH", "")
        session_secret = os.getenv("AUTH_SESSION_SECRET", "")
        if not password_hash or not session_secret:
            raise ValueError("required authentication settings are missing")
        session_ttl = int(os.getenv("AUTH_SESSION_TTL_SECONDS", "28800"))
        auth_manager = AuthManager(password_hash, session_secret, session_ttl=session_ttl)
        write_allowed_origin = os.getenv(
            "API_WRITE_ALLOWED_ORIGIN", "https://paperharbor.duckdns.org"
        ).strip().rstrip("/")
        parsed_origin = urlsplit(write_allowed_origin)
        trusted_proxy_ips = tuple(
            str(ip_address(item.strip()))
            for item in os.getenv("API_TRUSTED_PROXY_IPS", "127.0.0.1,::1").split(",")
            if item.strip()
        )
        if not trusted_proxy_ips:
            raise ValueError("at least one trusted proxy address is required")
        if (parsed_origin.scheme != "https" or not parsed_origin.hostname
                or parsed_origin.username or parsed_origin.password
                or parsed_origin.path or parsed_origin.query or parsed_origin.fragment):
            raise ValueError("write origin must be an HTTPS origin")
    except (TypeError, ValueError):
        raise SystemExit("Paper API认证配置无效；请检查服务端认证环境变量") from None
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
        for item in os.getenv("API_ALLOWED_HOSTS", "localhost,127.0.0.1,paperharbor.duckdns.org").split(",")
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
        # Expose the independent cash ledger strictly as a read-only audit
        # surface. It is not yet atomically integrated with ordinary strategy
        # fills, so it must never be injected into PaperTradingService as an
        # execution-readiness gate or presented as a unified live balance.
        unified_portfolio_ledger = UnifiedPaperPortfolioLedger(
            os.getenv(
                "PAPER_UNIFIED_PORTFOLIO_DB_PATH",
                "data/unified_portfolio.sqlite3",
            ),
            account_id=config.account_key,
            initial_usdt="200",
        )
        alert_audit_log = SQLiteAlertAuditLog(
            os.getenv(
                "PAPER_ALERT_AUDIT_DB_PATH",
                "data/alert_audit.sqlite3",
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
            funding_history_store=funding_history_store,
            unified_portfolio_ledger=unified_portfolio_ledger,
            paper_order_state_store=runtime.service.order_state_store,
            paper_account_key=runtime.service.account_key,
            alert_audit_log=alert_audit_log,
            research_queue=research_queue,
            strategy_registry=strategy_registry,
            research_dataset_store=research_dataset_store,
            equity_market_data_provider=equity_provider,
            allowed_hosts=hosts,
            cors_origins=origins,
            write_allowed_origin=write_allowed_origin,
            auth_manager=auth_manager,
            authentication_required=True,
            trusted_proxy_ips=trusted_proxy_ips,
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
        # Validate the complete HTTP server configuration before starting the
        # paper runtime. Any failure still follows the resource cleanup path.
        try:
            api_port = int(os.getenv("API_PORT", "8000"))
        except (TypeError, ValueError):
            raise SystemExit("API端口配置无效") from None
        server = uvicorn.Server(uvicorn.Config(
            application,
            host=os.getenv("API_HOST", "127.0.0.1"),
            port=api_port,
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
