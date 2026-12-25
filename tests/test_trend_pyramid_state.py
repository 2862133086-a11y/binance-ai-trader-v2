import pytest

from backend.trading.trend_pyramid_state import TrendPyramidStateStore


def _audit(**changes):
    value = {"audit_id": "audit-1", "version": 3, "status": "success",
             "passed": True, "created_at_ms": 1_800_000_000_000,
             "max_total_risk": 10.0,
             "projected_total_risk": 9.0, "risk_budget_hash": "risk-hash"}
    value.update(changes)
    return value


def _store(tmp_path, *, enabled=False):
    store = TrendPyramidStateStore(
        tmp_path / "pyramid.sqlite3", feature_enabled=enabled,
        clock_ms=lambda: 1_800_000_000_000,
    )
    store.register_position(
        position_id="pos-1", symbol="BTCUSDT", side="long",
        quantity=1, entry_price=100, stop_price=95,
    )
    return store


def _add(store, **changes):
    args = {"position_id": "pos-1", "event_id": "evt-1", "fill_id": "fill-1",
            "quantity": 0.1, "price": 110, "mark_price": 110,
            "estimated_exit_cost_quote": 0.1, "accrued_costs_quote": 0.1,
            "proposed_stop_price": 106, "expected_version": 0,
            "portfolio_audit": _audit()}
    args.update(changes)
    return store.apply_add_fill(**args)


def test_pyramid_is_disabled_by_default_and_never_submits_orders(tmp_path):
    store = _store(tmp_path)
    result = _add(store)
    assert result["status"] == "blocked"
    assert result["reason"] == "trend_pyramid_feature_disabled"
    assert store.get_position("pos-1")["add_count"] == 0


def test_atomic_add_fill_updates_position_and_is_idempotent(tmp_path):
    store = _store(tmp_path, enabled=True)
    result = _add(store)
    assert result["status"] == "success"
    assert result["position"]["add_count"] == 1
    assert result["position"]["version"] == 1
    assert result["position"]["average_entry_price"] == pytest.approx((100 + 11) / 1.1)
    duplicate = _add(store)
    assert duplicate["status"] == "duplicate"
    assert store.get_position("pos-1")["current_quantity"] == pytest.approx(1.1)


def test_add_requires_profit_small_size_tightened_risk_and_portfolio_audit(tmp_path):
    store = _store(tmp_path, enabled=True)
    assert _add(store, mark_price=100)["status"] == "blocked"
    assert _add(store, quantity=0.3)["reason"] == "add_size_exceeds_small_add_limit"
    assert _add(store, proposed_stop_price=95.1)["reason"] == "combined_stop_risk_must_not_increase"
    assert _add(store, portfolio_audit=_audit(passed=False))["reason"] == "portfolio_risk_audit_not_passed"
    assert _add(store, portfolio_audit=_audit(created_at_ms=1_800_000_000_000 - 5_001))["reason"] == "portfolio_risk_audit_not_passed"
    assert _add(store, portfolio_audit=_audit(projected_total_risk=11))["reason"] == "portfolio_risk_budget_exceeded"
    assert store.get_position("pos-1")["add_count"] == 0


def test_conflicting_duplicate_stale_version_and_max_add_count_fail_closed(tmp_path):
    store = _store(tmp_path, enabled=True)
    _add(store)
    with pytest.raises(ValueError, match="conflicting duplicate"):
        _add(store, quantity=0.2)
    with pytest.raises(ValueError, match="stale position version"):
        _add(store, event_id="evt-2", fill_id="fill-2")
    _add(store, event_id="evt-2", fill_id="fill-2", expected_version=1,
         proposed_stop_price=107,
         portfolio_audit=_audit(audit_id="audit-2", version=4))
    result = _add(store, event_id="evt-3", fill_id="fill-3", expected_version=2,
                  portfolio_audit=_audit(audit_id="audit-3", version=5))
    assert result["reason"] == "maximum_add_count_reached"


def test_invalid_audit_and_position_inputs_are_rejected(tmp_path):
    store = _store(tmp_path, enabled=True)
    with pytest.raises(ValueError):
        _add(store, portfolio_audit={})
    with pytest.raises(ValueError):
        store.register_position(
            position_id="bad", symbol="BTCUSDT", side="long",
            quantity=1, entry_price=100, stop_price=101,
        )
