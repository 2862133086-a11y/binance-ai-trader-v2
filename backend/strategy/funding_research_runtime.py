"""资金费率套利研究扫描运行器；只生成候选与研究快照，不执行任何模拟/真实订单。"""

from __future__ import annotations

import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from backend.market_data.archive_activity_guard import (
    DEFAULT_ACTIVITY_LOCK_DATABASE,
    activity_lease,
)
from backend.market_data.funding_arbitrage_history_store import (
    FundingArbitrageHistoryStore,
)
from backend.market_data.funding_arbitrage_market_data import (
    get_funding_arbitrage_market_snapshot,
)
from backend.strategy.funding_arbitrage_service import (
    evaluate_funding_arbitrage_symbol,
)
from backend.strategy.funding_rate_forecast import (
    predict_and_store_next_funding_rate_ewma,
)


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


@dataclass(frozen=True)
class FundingResearchConfig:
    symbols: tuple[str, ...]
    database_path: str = "data/funding_arbitrage_history.sqlite3"
    poll_interval_seconds: int = 300
    lookback_days: int = 365
    notional_usdt: float = 100.0
    holding_period_hours: float = 8.0
    fee_rate: float = 0.001
    slippage_rate: float = 0.0005
    basis_risk_buffer_rate: float = 0.001
    funding_haircut: float = 0.5
    min_samples: int = 5
    max_samples: int = 50
    shared_group_access: bool = False

    def __post_init__(self):
        if (
            not isinstance(self.symbols, tuple) or not self.symbols
            or len(self.symbols) > 20 or len(set(self.symbols)) != len(self.symbols)
            or any(
                not isinstance(symbol, str) or not symbol
                or symbol != symbol.strip().upper()
                or not symbol.isalnum() or len(symbol) > 30
                for symbol in self.symbols
            )
        ):
            raise ValueError("symbols必须是1到20个唯一规范化交易对")
        if not isinstance(self.database_path, str) or not self.database_path.strip():
            raise ValueError("database_path不能为空")
        if (
            isinstance(self.poll_interval_seconds, bool)
            or not isinstance(self.poll_interval_seconds, int)
            or not 30 <= self.poll_interval_seconds <= 86_400
        ):
            raise ValueError("poll_interval_seconds必须在30到86400之间")
        if (
            isinstance(self.lookback_days, bool)
            or not isinstance(self.lookback_days, int)
            or not 30 <= self.lookback_days <= 3650
        ):
            raise ValueError("lookback_days必须在30到3650之间")
        for name in (
            "notional_usdt", "holding_period_hours",
            "fee_rate", "slippage_rate",
            "basis_risk_buffer_rate", "funding_haircut",
        ):
            value = getattr(self, name)
            if not _finite(value):
                raise ValueError(f"{name}必须是有限数字")
        if not 0 < self.notional_usdt <= 100_000:
            raise ValueError("notional_usdt必须大于0且不超过100000")
        if not 0 < self.holding_period_hours <= 24 * 30:
            raise ValueError("holding_period_hours必须在0到720之间")
        if not 0 <= self.fee_rate <= 0.01:
            raise ValueError("fee_rate超出范围")
        if not 0 <= self.slippage_rate <= 0.02:
            raise ValueError("slippage_rate超出范围")
        if not 0 <= self.basis_risk_buffer_rate <= 0.1:
            raise ValueError("basis_risk_buffer_rate超出范围")
        if not 0 <= self.funding_haircut <= 1:
            raise ValueError("funding_haircut必须在0到1之间")
        if not isinstance(self.shared_group_access, bool):
            raise ValueError("shared_group_access必须是布尔值")
        if (
            isinstance(self.min_samples, bool)
            or not isinstance(self.min_samples, int)
            or not 3 <= self.min_samples <= 50
            or isinstance(self.max_samples, bool)
            or not isinstance(self.max_samples, int)
            or not self.min_samples <= self.max_samples <= 200
        ):
            raise ValueError("资金费历史样本数量参数无效")

    @classmethod
    def from_env(cls, environ=None):
        values = os.environ if environ is None else environ
        enabled = values.get("FUNDING_RESEARCH_ENABLED", "").strip().lower()
        if enabled not in {"1", "true", "yes", "on"}:
            raise RuntimeError("资金费研究运行器默认关闭，必须显式设置FUNDING_RESEARCH_ENABLED=true")
        symbols = tuple(dict.fromkeys(
            item.strip().upper()
            for item in values.get("FUNDING_RESEARCH_SYMBOLS", "").split(",")
            if item.strip()
        ))
        return cls(
            symbols=symbols,
            database_path=str(Path(
                values.get(
                    "FUNDING_RESEARCH_DB_PATH",
                    "data/funding_arbitrage_history.sqlite3",
                )
            ).expanduser()),
            poll_interval_seconds=int(values.get("FUNDING_RESEARCH_POLL_SECONDS", "300")),
            lookback_days=int(values.get("FUNDING_RESEARCH_LOOKBACK_DAYS", "365")),
            notional_usdt=float(values.get("FUNDING_RESEARCH_NOTIONAL_USDT", "100")),
            holding_period_hours=float(values.get("FUNDING_RESEARCH_HOLDING_HOURS", "8")),
            fee_rate=float(values.get("FUNDING_RESEARCH_FEE_RATE", "0.001")),
            slippage_rate=float(values.get("FUNDING_RESEARCH_SLIPPAGE_RATE", "0.0005")),
            basis_risk_buffer_rate=float(values.get("FUNDING_RESEARCH_BASIS_BUFFER_RATE", "0.001")),
            funding_haircut=float(values.get("FUNDING_RESEARCH_HAIRCUT", "0.5")),
            min_samples=int(values.get("FUNDING_RESEARCH_MIN_SAMPLES", "5")),
            max_samples=int(values.get("FUNDING_RESEARCH_MAX_SAMPLES", "50")),
            shared_group_access=values.get(
                "FUNDING_RESEARCH_SHARED_GROUP_ACCESS", ""
            ).strip().lower() in {"1", "true", "yes", "on"},
        )


class FundingResearchRuntime:
    """持续扫描下一次结算机会并登记证据；永远不调用执行器或下单方法。"""

    def __init__(
        self,
        config,
        *,
        history_store=None,
        snapshot_fetcher=None,
        evaluator=None,
        clock=None,
    ):
        if not isinstance(config, FundingResearchConfig):
            raise ValueError("config必须是FundingResearchConfig")
        self.config = config
        self.history_store = history_store or FundingArbitrageHistoryStore(
            config.database_path,
            shared_group_access=config.shared_group_access,
        )
        self.snapshot_fetcher = snapshot_fetcher or get_funding_arbitrage_market_snapshot
        self.evaluator = evaluator or evaluate_funding_arbitrage_symbol
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.stop_event = threading.Event()

    def run_once(self):
        reports = []
        now_ms = self.clock()
        if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
            raise ValueError("研究运行时钟必须返回正毫秒整数")
        start_time_ms = max(1, now_ms - self.config.lookback_days * 86_400_000)

        for symbol in self.config.symbols:
            try:
                snapshot = self.snapshot_fetcher(symbol)
                if not isinstance(snapshot, dict) or snapshot.get("status") != "success":
                    reason = (
                        snapshot.get("message", "市场快照不可用")
                        if isinstance(snapshot, dict) else "市场快照格式无效"
                    )
                    reports.append({
                        "status": "hold", "symbol": symbol,
                        "reason": reason, "decision": "HOLD",
                    })
                    continue

                evaluated_at = snapshot.get("timestamp_ms")
                target_time = snapshot.get("next_funding_time_ms")
                interval_hours = snapshot.get("funding_interval_hours")
                if (
                    snapshot.get("symbol") != symbol
                    or isinstance(evaluated_at, bool) or not isinstance(evaluated_at, int)
                    or evaluated_at <= 0
                    or evaluated_at > now_ms + 1000
                    or now_ms - evaluated_at > 5000
                    or isinstance(target_time, bool) or not isinstance(target_time, int)
                    or target_time <= evaluated_at
                    or not _finite(interval_hours) or not 0 < interval_hours <= 24
                    or target_time - evaluated_at > float(interval_hours) * 3_600_000 + 60_000
                ):
                    reports.append({
                        "status": "hold", "symbol": symbol,
                        "reason": "市场快照时间或结算间隔无效",
                        "decision": "HOLD",
                    })
                    continue

                with activity_lease(
                    DEFAULT_ACTIVITY_LOCK_DATABASE,
                    "funding-research-runtime",
                ):
                    history = self.history_store.load_settlement_events(
                        symbol,
                        start_time_ms=start_time_ms,
                        end_time_ms=evaluated_at,
                    )
                    forecast = predict_and_store_next_funding_rate_ewma(
                        self.history_store,
                        symbol=symbol,
                        history=[
                            {
                                "timestamp_ms": item["timestamp_ms"],
                                "funding_rate": item["funding_rate"],
                            }
                            for item in history
                        ],
                        forecast_timestamp_ms=evaluated_at,
                        target_funding_time_ms=target_time,
                        funding_interval_hours=interval_hours,
                        min_samples=self.config.min_samples,
                        max_samples=self.config.max_samples,
                    )
                    if forecast.get("status") == "success":
                        evaluation = self.evaluator(
                            symbol,
                            forecast=forecast["forecast"],
                            holding_period_hours=self.config.holding_period_hours,
                            notional_usdt=self.config.notional_usdt,
                            fee_rate=self.config.fee_rate,
                            slippage_rate=self.config.slippage_rate,
                            basis_risk_buffer_rate=self.config.basis_risk_buffer_rate,
                            funding_haircut=self.config.funding_haircut,
                        )
                    else:
                        evaluation = {
                            "status": "hold",
                            "decision": "HOLD",
                            "reason": forecast.get("reason", "预测模型未通过准入"),
                            "mode": "research_only",
                        }

                    payload = {
                        "market_snapshot": {
                            key: snapshot.get(key)
                            for key in (
                                "spot_price", "perpetual_mark_price",
                                "next_funding_time_ms", "funding_interval_hours",
                                "funding_interval_source", "observed_last_funding_rate",
                                "spot_perpetual_basis_rate",
                            )
                        },
                        "forecast": forecast,
                        "evaluation": evaluation,
                        "execution_enabled": False,
                        "mode": "research_only",
                    }
                    stored = self.history_store.record_opportunity_snapshot(
                        symbol=symbol,
                        evaluated_at_ms=evaluated_at,
                        target_funding_time_ms=target_time,
                        payload=payload,
                    )
                    report = {
                        "status": "success" if stored["status"] == "stored" else "hold",
                        "symbol": symbol,
                        "decision": evaluation.get("decision", "HOLD"),
                        "reason": evaluation.get("reason"),
                        "forecast_status": forecast.get("status"),
                        "predicted_funding_rate": (
                            forecast.get("forecast", {}).get("predicted_funding_rate")
                        ),
                        "opportunity_snapshot_stored": True,
                        "execution_enabled": False,
                    }
                    # 将完整、带来源的准入结果交给独立纸面执行编排器。
                    # 研究运行器本身仍不执行交易，也不把研究标签改写成订单。
                    if (
                        evaluation.get("status") == "eligible"
                        and evaluation.get("decision") == "SIMULATED_CANDIDATE"
                    ):
                        report["candidate"] = evaluation
                    reports.append(report)
            except Exception as error:
                reports.append({
                    "status": "error",
                    "symbol": symbol,
                    "decision": "HOLD",
                    "reason": f"研究扫描失败：{error}",
                    "execution_enabled": False,
                })

        eligible = sum(
            item.get("decision") == "SIMULATED_CANDIDATE"
            for item in reports
        )
        return {
            "status": "success" if all(item["status"] != "error" for item in reports) else "partial",
            "mode": "research_only",
            "execution_enabled": False,
            "symbols_scanned": len(reports),
            "eligible_candidates": eligible,
            "reports": reports,
        }

    def run_forever(self, *, max_cycles=None):
        if max_cycles is not None and (
            isinstance(max_cycles, bool) or not isinstance(max_cycles, int)
            or max_cycles <= 0
        ):
            raise ValueError("max_cycles必须是正整数或None")
        cycles = 0
        last_result = None
        while not self.stop_event.is_set():
            last_result = self.run_once()
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            self.stop_event.wait(self.config.poll_interval_seconds)
        return {
            "status": "stopped",
            "mode": "research_only",
            "execution_enabled": False,
            "cycles": cycles,
            "last_result": last_result,
        }

    def stop(self):
        self.stop_event.set()


def main(argv=None):
    from backend.security.redaction import install_secret_redaction
    install_secret_redaction()
    del argv
    import json
    import signal

    try:
        config = FundingResearchConfig.from_env()
        with FundingArbitrageHistoryStore(
            config.database_path,
            shared_group_access=config.shared_group_access,
        ) as store:
            runtime = FundingResearchRuntime(config, history_store=store)
            previous_handlers = {}
            def request_stop(signum, frame):
                runtime.stop()
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous_handlers[signum] = signal.signal(signum, request_stop)
            try:
                result = runtime.run_forever()
            finally:
                for signum, handler in previous_handlers.items():
                    signal.signal(signum, handler)
    except Exception as error:
        print(json.dumps({
            "status": "error", "mode": "research_only",
            "execution_enabled": False, "reason": str(error),
        }, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
