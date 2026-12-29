"""Independent fail-closed quality gate for V3 adapter outputs.

This gate checks adapter status, required provenance metadata and freshness.
It does not repair/fill data, change scores, or connect to ranking/execution.
All timestamps are UTC milliseconds.
"""
from __future__ import annotations


from backend.strategy.altcoin_anomaly_v3_assembler import REQUIRED_ADAPTERS

MAX_AGE_MS = {
    "volume_slot": 30 * 60 * 1000,
    "taker_flow": 30 * 60 * 1000,
    "open_interest": 30 * 60 * 1000,
    "price": 30 * 60 * 1000,
    "order_book": 5 * 1000,
    "ma_trend": 65 * 60 * 1000,
    "volatility": 30 * 60 * 1000,
    "multi_timeframe": None,
    "funding": 5 * 60 * 1000,
    "btc_environment": 65 * 60 * 1000,
}
FUTURE_SKEW_MS = 60 * 1000


def _timestamp(value):
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and value > 0
    )


def _check_age(name, timestamp, now_ms, max_age_ms, failures):
    if not _timestamp(timestamp):
        failures.append({
            "code": "timestamp_missing_or_invalid",
            "adapter": name,
        })
        return
    age = now_ms - timestamp
    if age < -FUTURE_SKEW_MS:
        failures.append({
            "code": "timestamp_in_future",
            "adapter": name,
            "age_ms": age,
        })
    elif max_age_ms is not None and age > max_age_ms:
        failures.append({
            "code": "data_stale",
            "adapter": name,
            "age_ms": age,
            "max_age_ms": max_age_ms,
        })


def evaluate_v3_data_quality(
    adapter_results, *, now_ms, expected_symbol=None, source_attestations=None
):
    """Return an independent hard quality gate for the ten V3 adapters.

    Success requires every adapter to pass freshness/structure checks and an
    explicit per-adapter source attestation from the future fetch layer.
    The attestation must only be set after that layer validates exchange origin,
    symbol and response provenance; this gate does not authenticate the network.
    """
    if not isinstance(now_ms, int) or isinstance(now_ms, bool) or now_ms <= 0:
        raise ValueError("now_ms must be a positive integer")
    if expected_symbol is not None and (
        not isinstance(expected_symbol, str)
        or not expected_symbol
        or expected_symbol != expected_symbol.strip().upper()
        or not expected_symbol.isalnum()
        or len(expected_symbol) > 30
    ):
        raise ValueError("expected_symbol must be a normalized symbol")

    failures = []
    warnings = []
    source_attestations = source_attestations if isinstance(source_attestations, dict) else {}
    for adapter_name in REQUIRED_ADAPTERS:
        if source_attestations.get(adapter_name) is not True:
            failures.append({"code": "source_unverified", "adapter": adapter_name})
    adapter_statuses = {}
    missing = [name for name in REQUIRED_ADAPTERS if name not in adapter_results] if isinstance(adapter_results, dict) else list(REQUIRED_ADAPTERS)
    for name in missing:
        failures.append({"code": "adapter_missing", "adapter": name})
    if not isinstance(adapter_results, dict):
        return {
            "status": "invalid_data",
            "data_quality_passed": False,
            "failures": failures,
            "warnings": warnings,
            "checked_adapters": [],
            "source_authentication": "not_verified",
            "research_only": True,
            "trading_enabled": False,
        }

    for name in REQUIRED_ADAPTERS:
        if name not in adapter_results:
            adapter_statuses[name] = "missing"
            continue
        result = adapter_results[name]
        if not isinstance(result, dict):
            adapter_statuses[name] = "invalid_data"
            failures.append({"code": "adapter_result_invalid", "adapter": name})
            continue
        status = result.get("status")
        adapter_statuses[name] = status if status in ("success", "incomplete", "invalid_data") else "invalid_data"
        if status != "success":
            failures.append({
                "code": "adapter_not_successful",
                "adapter": name,
                "adapter_status": adapter_statuses[name],
            })
            continue
        if not isinstance(result.get("metrics"), dict):
            failures.append({"code": "adapter_metrics_missing", "adapter": name})
            continue

        if name in {
            "price", "ma_trend", "volatility", "multi_timeframe", "btc_environment"
        } and result.get("closed_candles_only") is not True:
            failures.append({"code": "closed_candle_attestation_missing", "adapter": name})

        if name == "volume_slot":
            if result.get("interval") != "15m":
                failures.append({"code": "interval_mismatch", "adapter": name})
            opened = result.get("current_slot_open_time_utc_ms")
            if not _timestamp(opened) or opened % (15 * 60 * 1000) != 0:
                failures.append({"code": "current_slot_timestamp_invalid", "adapter": name})
            else:
                _check_age(name, opened + 15 * 60 * 1000 - 1, now_ms, MAX_AGE_MS[name], failures)

        elif name == "taker_flow":
            if result.get("interval") != "15m" or result.get("closed_candle_count") != 21:
                failures.append({"code": "candle_window_metadata_invalid", "adapter": name})
            _check_age(name, result.get("timestamp_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "open_interest":
            if result.get("source") != "binance_futures_open_interest_hist" or result.get("period") != "15m":
                failures.append({"code": "source_or_period_mismatch", "adapter": name})
            _check_age(name, result.get("latest_timestamp_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "price":
            if result.get("interval") != "15m":
                failures.append({"code": "interval_mismatch", "adapter": name})
            _check_age(name, result.get("latest_close_time_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "order_book":
            if result.get("closed_snapshot_only") is not True:
                failures.append({"code": "snapshot_attestation_missing", "adapter": name})
            if result.get("market_impact_notional_usdt") != 1000.0:
                failures.append({"code": "market_impact_notional_mismatch", "adapter": name})
            _check_age(name, result.get("snapshot_timestamp_ms"), now_ms, MAX_AGE_MS[name], failures)
            received = result.get("received_at_ms")
            if not _timestamp(received) or received > now_ms + FUTURE_SKEW_MS:
                failures.append({"code": "receive_timestamp_invalid", "adapter": name})
            else:
                _check_age("order_book_receive", received, now_ms, MAX_AGE_MS[name], failures)

        elif name == "ma_trend":
            if result.get("interval") != "1h" or result.get("observation_count") != 51:
                failures.append({"code": "candle_window_metadata_invalid", "adapter": name})
            _check_age(name, result.get("latest_close_time_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "volatility":
            if result.get("interval") != "15m" or result.get("observation_count") != 53:
                failures.append({"code": "candle_window_metadata_invalid", "adapter": name})
            _check_age(name, result.get("latest_close_time_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "multi_timeframe":
            times = result.get("latest_close_times_ms")
            if not isinstance(times, dict) or set(times) != {"5m", "15m", "1h"}:
                failures.append({"code": "timeframe_timestamps_missing", "adapter": name})
            else:
                for timeframe, maximum_age in (
                    ("5m", 10 * 60 * 1000),
                    ("15m", 30 * 60 * 1000),
                    ("1h", 65 * 60 * 1000),
                ):
                    _check_age(f"multi_timeframe:{timeframe}", times.get(timeframe), now_ms, maximum_age, failures)

        elif name == "funding":
            if result.get("source") != "binance_usdm_premium_index":
                failures.append({"code": "source_mismatch", "adapter": name})
            if result.get("funding_rate_unit") != "decimal_fraction":
                failures.append({"code": "funding_rate_unit_mismatch", "adapter": name})
            if expected_symbol is not None and result.get("symbol") != expected_symbol:
                failures.append({"code": "symbol_mismatch", "adapter": name})
            _check_age(name, result.get("snapshot_time_ms"), now_ms, MAX_AGE_MS[name], failures)

        elif name == "btc_environment":
            if result.get("interval") != "1h" or result.get("observation_count") != 4:
                failures.append({"code": "candle_window_metadata_invalid", "adapter": name})
            _check_age(name, result.get("latest_close_time_ms"), now_ms, MAX_AGE_MS[name], failures)

    passed = not failures
    return {
        "status": "passed" if passed else "failed",
        "data_quality_passed": passed,
        "failures": failures,
        "warnings": warnings,
        "adapter_statuses": adapter_statuses,
        "checked_adapters": [name for name in REQUIRED_ADAPTERS if name in adapter_results],
        "max_age_ms": dict(MAX_AGE_MS),
        "future_timestamp_tolerance_ms": FUTURE_SKEW_MS,
        "source_authentication": "fetch_layer_attested" if passed else "not_verified_or_quality_failed",
        "automatic_repair": False,
        "missing_data_filled": False,
        "research_only": True,
        "trading_enabled": False,
    }
