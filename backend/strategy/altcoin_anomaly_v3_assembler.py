"""Fail-closed assembly of normalized V3 adapter outputs.

This module combines already-derived metrics only. It does not fetch data,
declare data quality passed, score assets, rank candidates or submit orders.
"""
from __future__ import annotations

from backend.strategy.altcoin_anomaly_score_v3 import AUX_REQUIRED, CORE_REQUIRED

REQUIRED_ADAPTERS = (
    "volume_slot",
    "taker_flow",
    "open_interest",
    "price",
    "order_book",
    "ma_trend",
    "volatility",
    "multi_timeframe",
    "funding",
    "btc_environment",
)


def assemble_v3_metrics(adapter_results):
    """Merge the ten V3 adapter results into the scorer's normalized dict.

    All adapters must return status='success' and a metrics dictionary.
    Duplicate keys are accepted only when their values agree (the OI adapter
    intentionally echoes price_change_1h_percent supplied by the price adapter).
    Missing/failed adapters or required metrics fail closed. This function does
    not evaluate the separate data-quality gate.
    """
    if not isinstance(adapter_results, dict):
        raise ValueError("adapter_results must be a dict")

    missing_adapters = [
        name for name in REQUIRED_ADAPTERS if name not in adapter_results
    ]
    if missing_adapters:
        return {
            "status": "incomplete",
            "metrics": None,
            "missing_adapters": missing_adapters,
        }

    adapter_statuses = {}
    failures = []
    for name in REQUIRED_ADAPTERS:
        result = adapter_results[name]
        if not isinstance(result, dict):
            adapter_statuses[name] = "invalid_data"
            failures.append(name)
            continue
        status = result.get("status")
        adapter_statuses[name] = status if status in (
            "success", "incomplete", "invalid_data"
        ) else "invalid_data"
        if status != "success" or not isinstance(result.get("metrics"), dict):
            failures.append(name)

    if failures:
        aggregate_status = (
            "invalid_data"
            if any(value == "invalid_data" for value in adapter_statuses.values())
            else "incomplete"
        )
        return {
            "status": aggregate_status,
            "metrics": None,
            "failed_adapters": failures,
            "adapter_statuses": adapter_statuses,
        }

    metrics = {}
    metric_sources = {}
    conflicts = []
    for name in REQUIRED_ADAPTERS:
        for key, value in adapter_results[name]["metrics"].items():
            if key in metrics:
                if metrics[key] != value:
                    conflicts.append(key)
                continue
            metrics[key] = value
            metric_sources[key] = name

    if conflicts:
        return {
            "status": "invalid_data",
            "metrics": None,
            "conflicting_metrics": sorted(set(conflicts)),
            "adapter_statuses": adapter_statuses,
        }

    required = CORE_REQUIRED + AUX_REQUIRED
    missing_metrics = [
        key for key in required if key not in metrics or metrics[key] is None
    ]
    if missing_metrics:
        return {
            "status": "incomplete",
            "metrics": None,
            "missing_metrics": missing_metrics,
            "adapter_statuses": adapter_statuses,
        }

    return {
        "status": "success",
        "metrics": metrics,
        "adapter_statuses": adapter_statuses,
        "metric_sources": metric_sources,
        "core_required_count": len(CORE_REQUIRED),
        "auxiliary_required_count": len(AUX_REQUIRED),
        "data_quality_gate_evaluated": False,
        "research_only": True,
        "trading_enabled": False,
    }
