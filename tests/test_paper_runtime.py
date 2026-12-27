import threading
import time

import pytest

from backend.trading import paper_runtime as runtime_module
from backend.market_data.latency_metrics import LatencyMetrics
from backend.trading.paper_runtime import (
    PaperRuntimeConfig,
    PaperTradingRuntime,
    runtime_exit_code,
)


def valid_environment(**overrides):
    values = {
        "PAPER_RUNTIME_ENABLED": "true",
        "TRADING_MODE": "paper",
        "LIVE_TRADING_ENABLED": "false",
        "PAPER_RUNTIME_SYMBOLS": "BTCUSDT,ETHUSDT",
    }
    values.update(overrides)
    return values


def test_runtime_config_requires_explicit_enable_and_symbols():
    with pytest.raises(RuntimeError, match="PAPER_RUNTIME_ENABLED"):
        PaperRuntimeConfig.from_env({})
    with pytest.raises(ValueError, match="至少一个交易对"):
        PaperRuntimeConfig.from_env(valid_environment(PAPER_RUNTIME_SYMBOLS=" , "))
    with pytest.raises(ValueError, match="最多监控20个"):
        PaperRuntimeConfig.from_env(
            valid_environment(
                PAPER_RUNTIME_SYMBOLS=",".join(f"COIN{i}USDT" for i in range(21))
            )
        )


def test_runtime_config_is_paper_only_and_execution_is_opt_in():
    config = PaperRuntimeConfig.from_env(valid_environment())
    assert config.symbols == ("BTCUSDT", "ETHUSDT")
    assert config.execute is False
    assert config.scan_interval_seconds == 300
    assert config.position_guard_seconds == 5

    with pytest.raises(RuntimeError, match="禁止启用LIVE"):
        PaperRuntimeConfig.from_env(
            valid_environment(LIVE_TRADING_ENABLED="true")
        )
    with pytest.raises(RuntimeError, match="只允许TRADING_MODE=paper"):
        PaperRuntimeConfig.from_env(
            valid_environment(TRADING_MODE="live")
        )


def test_runtime_config_uses_deployed_database_path_with_legacy_fallback(tmp_path):
    deployed_path = tmp_path / "deployed-paper.sqlite3"
    legacy_path = tmp_path / "legacy-paper.sqlite3"

    deployed = PaperRuntimeConfig.from_env(valid_environment(
        PAPER_RUNTIME_DB_PATH=str(deployed_path),
        PAPER_ORDER_DB_PATH=str(legacy_path),
    ))
    assert deployed.database_path == str(deployed_path)

    legacy = PaperRuntimeConfig.from_env(valid_environment(
        PAPER_ORDER_DB_PATH=str(legacy_path),
    ))
    assert legacy.database_path == str(legacy_path)


def test_runtime_config_rejects_invalid_intervals_and_scan_periods():
    with pytest.raises(ValueError, match="仅支持"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_RUNTIME_KLINE_INTERVAL="1m")
        )
    with pytest.raises(ValueError, match="60到3600"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_RUNTIME_SCAN_INTERVAL_SECONDS="5")
        )
    with pytest.raises(ValueError, match="1到300"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_RUNTIME_POSITION_GUARD_SECONDS="0")
        )


class FakeService:
    def __init__(self, depth, readiness=None, fail_guard_start=False, fail_readiness=False):
        self.depth_websocket = depth
        self.readiness = readiness or {"status": "ready"}
        self.fail_guard_start = fail_guard_start
        self.fail_readiness = fail_readiness
        self.results = []
        self.closed = False
        self.guard_intervals = []
        self.symbol_calls = []

    def handle_market_data_gap(self, payload):
        return {"status": "ignored"}

    def create_websocket(self, symbols):
        raise AssertionError("test supplies ticker websocket")

    def get_execution_readiness(self):
        if self.fail_readiness:
            raise RuntimeError("simulated readiness failure")
        return self.readiness

    def start_position_guard(self, interval_seconds):
        self.guard_intervals.append(interval_seconds)
        if self.fail_guard_start:
            raise RuntimeError("simulated guard startup failure")
        return True

    def evaluate_symbol(self, **kwargs):
        self.symbol_calls.append(kwargs)
        result = {"status": "hold", "symbol": kwargs["symbol"], "decision": "HOLD"}
        self.results.append(result)
        return result

    def close(self):
        self.closed = True
        return True


class FakeWebSocket:
    def __init__(self):
        self.stopped = threading.Event()
        self.started = threading.Event()
        self.on_gap = None

    def start(self):
        self.started.set()
        self.stopped.wait(2)

    def run_forever(self):
        self.started.set()
        self.stopped.wait(2)

    def stop(self):
        self.stopped.set()
        return {"status": "stopping"}


def test_runtime_requests_bounded_account_lease_recovery(monkeypatch, tmp_path):
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)
    captured = {}

    class FakeStore:
        def __init__(self, path):
            captured["database_path"] = path

    def build_service(**kwargs):
        captured.update(kwargs)
        return service

    monkeypatch.setattr(runtime_module, "PaperOrderStateStore", FakeStore)
    monkeypatch.setattr(runtime_module, "PaperTradingService", build_service)

    runtime = PaperTradingRuntime(
        PaperRuntimeConfig(
            symbols=("BTCUSDT",),
            database_path=str(tmp_path / "paper.sqlite3"),
        ),
        depth_websocket=depth,
        ticker_websocket=ticker,
    )

    assert captured["database_path"].endswith("paper.sqlite3")
    assert captured["require_account_lease"] is True
    assert captured["account_lease_acquire_timeout_seconds"] == 65.0
    assert runtime.service is service


def test_runtime_shares_market_latency_metrics_with_ticker_and_depth_and_exposes_snapshot():
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    metrics = LatencyMetrics()
    runtime = PaperTradingRuntime(
        PaperRuntimeConfig(symbols=("BTCUSDT",)),
        service=FakeService(depth),
        depth_websocket=depth,
        ticker_websocket=ticker,
        latency_metrics=metrics,
    )

    assert depth.latency_metrics is metrics
    assert ticker.latency_metrics is metrics
    metrics.record_market_data("BTCUSDT", 1_000, received_time_ms=1_025)
    snapshot = runtime.status_snapshot()
    assert snapshot["latency"]["market_data_event_to_receive"]["BTCUSDT"]["p50_ms"] == 25
    assert snapshot["latency"]["trading_authorized"] is False


def test_runtime_status_snapshot_exposes_latest_scan_without_mutating_internal_results():
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)
    config = PaperRuntimeConfig(symbols=("BTCUSDT", "ETHUSDT"))
    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
    )

    results = runtime._scan_once()
    snapshot = runtime.status_snapshot()
    snapshot["results"][0]["decision"] = "MUTATED"
    snapshot["results"][0]["nested"] = {"reasons": ["changed"]}
    with runtime._status_lock:
        runtime._last_scan_results[0]["nested"] = {"reasons": ["original"]}
    nested_snapshot = runtime.status_snapshot()
    nested_snapshot["results"][0]["nested"]["reasons"].append("mutated")

    assert len(results) == 2
    assert snapshot["status"] == "starting"
    assert snapshot["scanned_symbol_count"] == 0
    assert snapshot["last_scan_at_ms"] is not None
    assert runtime.status_snapshot()["results"][0]["decision"] == "HOLD"
    assert runtime.status_snapshot()["results"][0]["nested"]["reasons"] == ["original"]


def test_runtime_runs_one_paper_only_cycle_and_shuts_down_all_workers():
    config = PaperRuntimeConfig(
        symbols=("BTCUSDT", "SOLUSDT"),
        execute=False,
        scan_interval_seconds=60,
    )
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)

    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
    )
    result = runtime.run(max_cycles=1)

    assert result["status"] == "stopped"
    assert result["shutdown_clean"] is True
    assert result["execute_enabled"] is False
    assert result["cycles"] == 1
    assert result["scanned_symbol_count"] == 2
    assert len(result["results"]) == 2
    assert [call["symbol"] for call in service.symbol_calls] == [
        "BTCUSDT", "SOLUSDT"
    ]
    assert [call["is_altcoin"] for call in service.symbol_calls] == [
        False, True
    ]
    assert all(call["execute"] is False for call in service.symbol_calls)
    assert service.guard_intervals == [5.0]
    assert service.closed is True
    assert depth.stopped.is_set()
    assert ticker.stopped.is_set()
    assert depth.on_gap == service.handle_market_data_gap


def test_runtime_fails_closed_before_starting_market_data_if_account_not_ready():
    config = PaperRuntimeConfig(symbols=("BTCUSDT",))
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(
        depth,
        readiness={
            "status": "reconciliation_required",
            "reason": "存在未终结订单",
        },
    )
    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
    )

    result = runtime.run(max_cycles=1)

    assert result["status"] == "reconciliation_required"
    assert result["shutdown_clean"] is True
    assert service.symbol_calls == []
    assert service.guard_intervals == []
    assert service.closed is True
    assert not depth.started.is_set()
    assert not ticker.started.is_set()


def test_runtime_rejects_invalid_cycle_limit():
    config = PaperRuntimeConfig(symbols=("BTCUSDT",))
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    runtime = PaperTradingRuntime(
        config,
        service=FakeService(depth),
        depth_websocket=depth,
        ticker_websocket=ticker,
    )
    with pytest.raises(ValueError, match="正整数"):
        runtime.run(max_cycles=0)



def test_runtime_config_rejects_noncanonical_or_invalid_direct_construction():
    with pytest.raises(ValueError, match="唯一、规范化"):
        PaperRuntimeConfig(symbols=("btcusdt",))
    with pytest.raises(ValueError, match="唯一、规范化"):
        PaperRuntimeConfig(symbols=("BTCUSDT", "BTCUSDT"))
    with pytest.raises(ValueError, match="scan_interval_seconds"):
        PaperRuntimeConfig(symbols=("BTCUSDT",), scan_interval_seconds=True)


def test_unexpected_background_worker_exit_stops_scheduler():
    config = PaperRuntimeConfig(symbols=("BTCUSDT",))
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)
    stop_event = threading.Event()
    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
        stop_event=stop_event,
    )

    runtime._run_background("ticker", lambda: None)

    assert stop_event.is_set()
    assert runtime._background_error == "ticker:unexpected_exit"


@pytest.mark.parametrize("failure", ["readiness", "guard"])
def test_runtime_always_closes_service_after_startup_failure(failure):
    config = PaperRuntimeConfig(symbols=("BTCUSDT",))
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(
        depth,
        fail_readiness=failure == "readiness",
        fail_guard_start=failure == "guard",
    )
    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
    )

    result = runtime.run(max_cycles=1)

    assert result["status"] == "runtime_error"
    assert result["shutdown_clean"] is True
    assert result["runtime_error"] == "RuntimeError"
    assert service.closed is True
    assert depth.stopped.is_set()
    assert ticker.stopped.is_set()


@pytest.mark.parametrize(
    "result,expected",
    [
        ({"status": "stopped", "shutdown_clean": True}, 0),
        ({"status": "reconciliation_required", "shutdown_clean": True}, 0),
        ({"status": "background_error", "shutdown_clean": True}, 1),
        ({"status": "runtime_error", "shutdown_clean": True}, 1),
        ({"status": "shutdown_blocked", "shutdown_clean": False}, 1),
        (None, 1),
    ],
)
def test_runtime_exit_code_distinguishes_clean_stop_from_service_failure(result, expected):
    assert runtime_exit_code(result) == expected


def test_systemd_unit_uses_hardened_paper_only_service_defaults():
    from pathlib import Path

    unit_path = (
        Path(__file__).resolve().parents[1]
        / "deploy"
        / "systemd"
        / "binance-paper-runtime.service"
    )
    unit = unit_path.read_text(encoding="utf-8")

    assert "User=binance-trader" in unit
    assert "NoNewPrivileges=true" in unit
    assert "ProtectSystem=strict" in unit
    assert "ProtectHome=true" in unit
    assert "StateDirectory=binance-ai-trader" in unit
    assert "Restart=on-failure" in unit
    assert "/opt/binance-ai-trader-v2/.venv/bin/python -m backend.trading.paper_runtime" in unit


def test_runtime_config_defaults_and_overrides_higher_timeframe_confirmations():
    five_minute = PaperRuntimeConfig.from_env(valid_environment())
    assert five_minute.confirmation_intervals == ("15m", "1h")

    fifteen_minute = PaperRuntimeConfig.from_env(
        valid_environment(PAPER_RUNTIME_KLINE_INTERVAL="15m")
    )
    assert fifteen_minute.confirmation_intervals == ("1h", "4h")

    one_hour = PaperRuntimeConfig.from_env(
        valid_environment(PAPER_RUNTIME_KLINE_INTERVAL="1h")
    )
    assert one_hour.confirmation_intervals == ("4h", "1d")

    custom = PaperRuntimeConfig.from_env(
        valid_environment(PAPER_RUNTIME_CONFIRMATION_INTERVALS="1h")
    )
    assert custom.confirmation_intervals == ("1h",)

    with pytest.raises(ValueError, match="高于基础周期"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_RUNTIME_CONFIRMATION_INTERVALS="1m")
        )


def test_runtime_config_requires_strategy_registry_and_id_together():
    with pytest.raises(ValueError, match="必须同时配置"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_STRATEGY_ID="trend_following")
        )
    with pytest.raises(ValueError, match="必须同时配置"):
        PaperRuntimeConfig.from_env(
            valid_environment(PAPER_STRATEGY_REGISTRY_PATH="data/registry.sqlite3")
        )
    config = PaperRuntimeConfig.from_env(valid_environment(
        PAPER_STRATEGY_REGISTRY_PATH="data/registry.sqlite3",
        PAPER_STRATEGY_ID="trend_following",
    ))
    assert config.strategy_id == "trend_following"
    assert config.strategy_registry_path.endswith("registry.sqlite3")


def test_runtime_can_release_account_resources_before_run_thread_starts():
    config = PaperRuntimeConfig(symbols=("BTCUSDT",))
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)
    runtime = PaperTradingRuntime(
        config,
        service=service,
        depth_websocket=depth,
        ticker_websocket=ticker,
    )

    assert runtime.shutdown_before_start() is True
    assert service.closed is True
    assert depth.stopped.is_set()
    assert ticker.stopped.is_set()
    assert runtime.status_snapshot()["status"] == "stopped"
    with pytest.raises(RuntimeError, match="只能启动或关闭一次"):
        runtime.run(max_cycles=1)


def test_runtime_constructor_failure_closes_service_and_depth_socket(monkeypatch):
    class Registry:
        def __init__(self, _path):
            pass

        def get_active(self, _strategy_id):
            return None

    monkeypatch.setattr(runtime_module, "StrategyRegistry", Registry)
    config = PaperRuntimeConfig(
        symbols=("BTCUSDT",),
        strategy_id="trend",
        strategy_registry_path="unused.sqlite3",
    )
    depth = FakeWebSocket()
    ticker = FakeWebSocket()
    service = FakeService(depth)

    with pytest.raises(RuntimeError, match="没有已人工激活的版本"):
        PaperTradingRuntime(
            config,
            service=service,
            depth_websocket=depth,
            ticker_websocket=ticker,
        )

    assert service.closed is True
    assert depth.stopped.is_set()
