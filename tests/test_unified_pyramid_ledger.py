from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from backend.risk.unified_portfolio_risk import (
    UnifiedPortfolioRiskLimits, UnifiedPortfolioRiskManager,
)
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger
from backend.trading.unified_pyramid_ledger import UnifiedPortfolioPyramidLedger
from backend.trading.paper_order_state import PaperOrderStateStore


def _risk_position():
    return {
        "asset_class": "crypto", "symbol": "BTCUSDT", "side": "long",
        "quote_currency": "USDT", "quote_to_base_rate": 1.0, "notional_base": 100.0,
        "margin_required_base": 100.0, "stop_risk_base": 0.5,
        "gap_stress_loss_base": 0.0, "is_altcoin": False,
        "short_approved": False, "fx_rate_fresh": True,
        "margin_model_ready": True, "gap_stress_tested": True,
        "liquidity_ok": True, "margin_coverage_ok": True,
    }


def _setup(tmp_path, *, enabled=False, clock=1_800_000_000_000):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "unified.sqlite3",
                                         clock_ms=lambda: clock)
    pyramid = UnifiedPortfolioPyramidLedger(
        ledger, feature_enabled=enabled, risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: clock,
    )
    ledger.reserve_cash("reserve-btc-event", reservation_id="btc-margin",
                       asset_class="crypto", currency="USDT", amount="100")
    pyramid.register_position(
        position_id="btc-position", reservation_id="btc-margin",
        risk_position=_risk_position(),
        quantity=1, entry_price=100, mark_price=100, stop_price=99.5,
    )
    pyramid.attest_portfolio_snapshot(snapshot_id="snap-1",
        expected_position_versions={"btc-position": 0}, now_ms=clock)
    return ledger, pyramid


def _fill(**changes):
    args = {
        "position_id": "btc-position", "intent_id": "intent-1",
        "intent_complete": True, "event_id": "pyr-event-1",
        "fill_id": "pyr-fill-1", "quantity": 0.1, "price": 110,
        "mark_price": 110, "mark_time_ms": 1_800_000_000_000,
        "proposed_stop_price": 100.5,
        "fee_quote": 0.01, "accrued_costs_quote": 0.01,
        "margin_increment_base": 11, "account_equity_base": 200,
        "expected_version": 0, "portfolio_snapshot_id": "snap-1",
    }
    args.update(changes)
    return args


def test_pyramid_is_disabled_by_default_and_shares_unified_ledger(tmp_path):
    ledger, pyramid = _setup(tmp_path)
    result = pyramid.apply_add_fill(**_fill())
    assert result["status"] == "blocked"
    assert result["reason"] == "trend_pyramid_feature_disabled"
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "200"
    assert pyramid.get_position("btc-position")["version"] == 0


def test_add_fill_and_unified_cash_fee_are_atomic_and_idempotent(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    result = pyramid.apply_add_fill(**_fill())
    assert result["status"] == "success"
    assert result["position"]["version"] == 1
    assert result["position"]["quantity"] == pytest.approx(1.1)
    assert result["position"]["average_entry_price"] == pytest.approx(100.9090909091)
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "199.99"
    assert float(ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(111.0)
    with ledger._connect() as db:
        reservation = db.execute(
            "SELECT amount,remaining FROM portfolio_reservations WHERE reservation_id='btc-margin'"
        ).fetchone()
    assert float(reservation["amount"]) == pytest.approx(111.0)
    assert float(reservation["remaining"]) == pytest.approx(111.0)
    assert ledger.get_event("pyr-event-1")["event_type"] == "trend_pyramid_paper_fill"
    assert pyramid.apply_add_fill(**_fill())["status"] == "duplicate"
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "199.99"


def test_risk_recalculation_blocks_over_budget_and_snapshot_incomplete(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    assert pyramid.apply_add_fill(**_fill(portfolio_snapshot_id="missing"))["reason"] == "portfolio_snapshot_stale_or_missing"
    assert pyramid.apply_add_fill(**_fill(mark_time_ms=1_800_000_000_000 - 5_001))["reason"] == "stale_or_missing_mark_price"
    result = pyramid.apply_add_fill(**_fill(account_equity_base=50))
    assert result["status"] == "blocked"
    assert result["reason"] == "unified_portfolio_risk_blocked"
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "200"


def test_conflicting_replay_stale_version_and_bad_stop_fail_closed(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    pyramid.apply_add_fill(**_fill())
    with pytest.raises(ValueError, match="conflicting duplicate"):
        pyramid.apply_add_fill(**_fill(quantity=0.2))
    stale = pyramid.apply_add_fill(**_fill(event_id="event-2", fill_id="fill-2"))
    assert stale["status"] == "blocked"
    assert stale["reason"] == "stale_unified_position_version"
    pyramid.attest_portfolio_snapshot(snapshot_id="snap-2",
        expected_position_versions={"btc-position": 1}, now_ms=1_800_000_000_000)
    second = pyramid.apply_add_fill(**_fill(intent_id="intent-2", event_id="event-2", fill_id="fill-2",
        expected_version=1, portfolio_snapshot_id="snap-2", mark_price=120,
        price=120, proposed_stop_price=102.2, margin_increment_base=12))
    assert second["status"] == "success"


def test_atomic_rollback_on_insufficient_fee_cash_and_bad_snapshot(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    result = pyramid.apply_add_fill(**_fill(fee_quote=300))
    assert result["reason"] == "insufficient_available_cash_for_margin_and_fee"
    assert pyramid.get_position("btc-position")["version"] == 0
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "200"



def test_concurrent_adds_serialize_and_only_one_consumes_snapshot(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    first = _fill()
    second = _fill(event_id="parallel-event-2", fill_id="parallel-fill-2")
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(pyramid.apply_add_fill, **first),
            pool.submit(pyramid.apply_add_fill, **second),
        ]
        results = [future.result() for future in futures]
    assert sum(result["status"] == "success" for result in results) == 1
    assert pyramid.get_position("btc-position")["version"] == 1
    assert pyramid.get_position("btc-position")["quantity"] == pytest.approx(1.1)


def test_restart_recovers_position_and_deduplicates_committed_fill(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    first = pyramid.apply_add_fill(**_fill())
    assert first["status"] == "success"
    reopened_ledger = UnifiedPaperPortfolioLedger(
        tmp_path / "unified.sqlite3", clock_ms=lambda: 1_800_000_000_000,
    )
    reopened = UnifiedPortfolioPyramidLedger(
        reopened_ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: 1_800_000_000_000,
    )
    assert reopened.get_position("btc-position")["version"] == 1
    assert reopened.apply_add_fill(**_fill())["status"] == "duplicate"



def test_partial_fills_share_one_intent_and_cumulative_size_cap(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    first = pyramid.apply_add_fill(**_fill(intent_complete=False))
    assert first["status"] == "success"
    assert first["position"]["add_count"] == 1
    pyramid.attest_portfolio_snapshot(snapshot_id="partial-snap-2",
        expected_position_versions={"btc-position": 1}, now_ms=1_800_000_000_000)
    overlapping = pyramid.apply_add_fill(**_fill(
        intent_id="intent-overlap", event_id="overlap-event", fill_id="overlap-fill",
        intent_complete=True, expected_version=1,
        portfolio_snapshot_id="partial-snap-2",
    ))
    assert overlapping["reason"] == "another_pyramid_intent_is_open"
    too_large = pyramid.apply_add_fill(**_fill(
        event_id="partial-event-2", fill_id="partial-fill-2",
        intent_complete=False, expected_version=1,
        portfolio_snapshot_id="partial-snap-2", quantity=0.15,
        price=110, mark_price=120, proposed_stop_price=102.2,
    ))
    assert too_large["reason"] == "add_size_exceeds_small_add_limit"
    final_partial = pyramid.apply_add_fill(**_fill(
        event_id="partial-event-3", fill_id="partial-fill-3",
        intent_complete=True, expected_version=1,
        portfolio_snapshot_id="partial-snap-2", quantity=0.1,
        price=120, mark_price=120, proposed_stop_price=102.2,
    ))
    assert final_partial["status"] == "success"
    assert final_partial["position"]["add_count"] == 1
    with ledger._connect() as db:
        intent = db.execute(
            "SELECT cumulative_notional,status FROM portfolio_trend_pyramid_intents WHERE intent_id='intent-1'"
        ).fetchone()
    assert intent["cumulative_notional"] == pytest.approx(23.0)
    assert intent["status"] == "completed"
    assert float(ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(122.0)



def test_add_recomputes_risk_across_every_attested_open_position(tmp_path):
    clock = 1_800_000_000_000
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "multi.sqlite3",
                                         clock_ms=lambda: clock)
    risk_manager = UnifiedPortfolioRiskManager(
        limits=UnifiedPortfolioRiskLimits(max_positions=2)
    )
    pyramid = UnifiedPortfolioPyramidLedger(
        ledger, feature_enabled=True, risk_manager=risk_manager,
        clock_ms=lambda: clock,
    )
    ledger.reserve_cash("reserve-btc-event", reservation_id="btc-margin",
                       asset_class="crypto", currency="USDT", amount="100")
    pyramid.register_position(
        position_id="btc-position", reservation_id="btc-margin",
        risk_position=_risk_position(),
        quantity=1, entry_price=100, mark_price=100, stop_price=99.5,
    )
    second_risk = _risk_position()
    second_risk.update({
        "symbol": "ETHUSDT", "notional_base": 50.0,
        "margin_required_base": 50.0,
    })
    ledger.reserve_cash("reserve-eth-event", reservation_id="eth-margin",
                       asset_class="crypto", currency="USDT", amount="50")
    pyramid.register_position(
        position_id="eth-position", reservation_id="eth-margin",
        risk_position=second_risk,
        quantity=1, entry_price=50, mark_price=50, stop_price=49.5,
    )
    pyramid.attest_portfolio_snapshot(
        snapshot_id="multi-snapshot",
        expected_position_versions={"btc-position": 0, "eth-position": 0},
        now_ms=clock,
    )
    blocked = pyramid.apply_add_fill(**_fill(
        account_equity_base=150, portfolio_snapshot_id="multi-snapshot",
    ))
    assert blocked["reason"] == "unified_portfolio_risk_blocked"
    allowed = pyramid.apply_add_fill(**_fill(
        account_equity_base=200, portfolio_snapshot_id="multi-snapshot",
    ))
    assert allowed["status"] == "success"
    assert len(allowed["risk_result"]["positions"]) == 2



def test_position_registration_requires_preexisting_unified_margin_reservation(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "missing-reservation.sqlite3")
    pyramid = UnifiedPortfolioPyramidLedger(ledger)
    with pytest.raises(ValueError, match="matching open unified-ledger margin reservation"):
        pyramid.register_position(
            position_id="btc-position", reservation_id="missing",
            risk_position=_risk_position(), quantity=1, entry_price=100,
            mark_price=100, stop_price=99.5,
        )
    assert pyramid.get_position("btc-position") is None



def test_open_partial_intent_is_recovered_read_only_after_restart(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    partial = pyramid.apply_add_fill(**_fill(intent_complete=False))
    assert partial["status"] == "success"
    reopened_ledger = UnifiedPaperPortfolioLedger(
        tmp_path / "unified.sqlite3", clock_ms=lambda: 1_800_000_000_000,
    )
    reopened = UnifiedPortfolioPyramidLedger(
        reopened_ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: 1_800_000_000_000,
    )
    pending = reopened.list_open_intents()
    assert len(pending) == 1
    assert pending[0]["intent_id"] == "intent-1"
    assert pending[0]["cumulative_quantity"] == pytest.approx(0.1)
    assert len(pending[0]["fills"]) == 1
    assert pending[0]["recovery_required"] is True
    assert pending[0]["automatic_order_resubmission"] is False
    assert pending[0]["trading_authorized"] is False



def test_snapshot_rejects_stale_marks_and_refresh_is_idempotent(tmp_path):
    clock = 1_800_000_000_000
    ledger, pyramid = _setup(tmp_path, enabled=True, clock=clock)
    later = clock + 6_000
    with pytest.raises(ValueError, match="stale or missing position marks"):
        pyramid.attest_portfolio_snapshot(
            snapshot_id="stale-mark-snapshot",
            expected_position_versions={"btc-position": 0},
            now_ms=later,
        )
    refreshed = pyramid.refresh_position_mark(
        position_id="btc-position", event_id="mark-refresh-1",
        mark_price=101, mark_time_ms=later, expected_version=0, now_ms=later,
    )
    assert refreshed["status"] == "success"
    assert refreshed["position"]["version"] == 1
    duplicate = pyramid.refresh_position_mark(
        position_id="btc-position", event_id="mark-refresh-1",
        mark_price=101, mark_time_ms=later, expected_version=0, now_ms=later,
    )
    assert duplicate["status"] == "duplicate"
    snapshot = pyramid.attest_portfolio_snapshot(
        snapshot_id="fresh-mark-snapshot",
        expected_position_versions={"btc-position": 1},
        now_ms=later,
    )
    assert snapshot["position_count"] == 1



def test_mark_refresh_cannot_reuse_a_cash_or_fill_event_id(tmp_path):
    clock = 1_800_000_000_000
    ledger, pyramid = _setup(tmp_path, enabled=True, clock=clock)
    pyramid.apply_add_fill(**_fill())
    with pytest.raises(ValueError, match="already used"):
        pyramid.refresh_position_mark(
            position_id="btc-position", event_id="pyr-event-1",
            mark_price=111, mark_time_ms=clock, expected_version=1, now_ms=clock,
        )



def test_process_crash_inside_pyramid_fill_transaction_rolls_back_everything(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    database = Path(ledger.database_path)
    with sqlite3.connect(database) as db:
        db.execute("""
            CREATE TRIGGER kill_during_pyramid_fill
            BEFORE INSERT ON portfolio_trend_pyramid_fills
            BEGIN
                SELECT kill_process_now();
            END
        """)
    child = r"""
import os
import sys
from contextlib import contextmanager
from backend.risk.unified_portfolio_risk import UnifiedPortfolioRiskManager
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger
from backend.trading.unified_pyramid_ledger import UnifiedPortfolioPyramidLedger

ledger = UnifiedPaperPortfolioLedger(
    sys.argv[1], clock_ms=lambda: 1_800_000_000_000,
)
original_connect = ledger._connect
@contextmanager
def connect_with_kill():
    with original_connect() as db:
        db.create_function("kill_process_now", 0, lambda: os._exit(79))
        yield db
ledger._connect = connect_with_kill
pyramid = UnifiedPortfolioPyramidLedger(
    ledger, feature_enabled=True, risk_manager=UnifiedPortfolioRiskManager(),
    clock_ms=lambda: 1_800_000_000_000,
)
pyramid.apply_add_fill(
    position_id="btc-position", intent_id="intent-1",
    intent_complete=True, event_id="pyr-event-1", fill_id="pyr-fill-1",
    quantity=0.1, price=110, mark_price=110,
    mark_time_ms=1_800_000_000_000, proposed_stop_price=100.5,
    fee_quote=0.01, accrued_costs_quote=0.01,
    margin_increment_base=11, account_equity_base=200,
    expected_version=0, portfolio_snapshot_id="snap-1",
    now_ms=1_800_000_000_000,
)
"""
    environment = os.environ.copy()
    environment["TRADING_MODE"] = "paper"
    environment["LIVE_TRADING_ENABLED"] = "false"
    result = subprocess.run(
        [sys.executable, "-c", child, str(database)],
        cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 79, result.stderr

    with sqlite3.connect(database) as db:
        db.execute("DROP TRIGGER kill_during_pyramid_fill")
    reopened_ledger = UnifiedPaperPortfolioLedger(
        database, clock_ms=lambda: 1_800_000_000_000,
    )
    reopened = UnifiedPortfolioPyramidLedger(
        reopened_ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: 1_800_000_000_000,
    )
    assert reopened.get_position("btc-position")["version"] == 0
    assert reopened_ledger.snapshot()["cash"]["USDT"]["balance"] == "200"
    assert float(reopened_ledger.snapshot()["cash"]["USDT"]["reserved"]) == pytest.approx(100)
    assert reopened.apply_add_fill(**_fill())["status"] == "success"
    assert reopened.get_position("btc-position")["version"] == 1



def test_pyramid_fills_from_two_os_processes_serialize_on_one_snapshot(tmp_path):
    ledger, _ = _setup(tmp_path, enabled=True)
    child = r"""
import json
import sys
from backend.risk.unified_portfolio_risk import UnifiedPortfolioRiskManager
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger
from backend.trading.unified_pyramid_ledger import UnifiedPortfolioPyramidLedger

ledger = UnifiedPaperPortfolioLedger(
    sys.argv[1], clock_ms=lambda: 1_800_000_000_000,
)
pyramid = UnifiedPortfolioPyramidLedger(
    ledger, feature_enabled=True, risk_manager=UnifiedPortfolioRiskManager(),
    clock_ms=lambda: 1_800_000_000_000,
)
result = pyramid.apply_add_fill(
    position_id="btc-position", intent_id="intent-" + sys.argv[2],
    intent_complete=True, event_id="process-event-" + sys.argv[2],
    fill_id="process-fill-" + sys.argv[2], quantity=0.1, price=110,
    mark_price=110, mark_time_ms=1_800_000_000_000,
    proposed_stop_price=100.5, fee_quote=0.01,
    accrued_costs_quote=0.01, margin_increment_base=11,
    account_equity_base=200, expected_version=0,
    portfolio_snapshot_id="snap-1", now_ms=1_800_000_000_000,
)
print(json.dumps({"status": result["status"], "reason": result.get("reason")}))
"""
    environment = os.environ.copy()
    environment["TRADING_MODE"] = "paper"
    environment["LIVE_TRADING_ENABLED"] = "false"
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", child, ledger.database_path, str(index)],
            cwd=Path(__file__).resolve().parents[1], env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        for index in (1, 2)
    ]
    outputs = [process.communicate(timeout=20) for process in processes]
    statuses = []
    for process, (stdout, stderr) in zip(processes, outputs):
        assert process.returncode == 0, stderr
        import json
        statuses.append(json.loads(stdout.strip())["status"])
    assert statuses.count("success") == 1
    assert statuses.count("blocked") == 1
    reopened = UnifiedPortfolioPyramidLedger(
        UnifiedPaperPortfolioLedger(
            ledger.database_path, clock_ms=lambda: 1_800_000_000_000,
        ),
        feature_enabled=True, risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: 1_800_000_000_000,
    )
    assert reopened.get_position("btc-position")["version"] == 1
    assert reopened.get_position("btc-position")["quantity"] == pytest.approx(1.1)


def test_pyramid_process_exit_after_commit_recovers_and_deduplicates(tmp_path):
    ledger, _ = _setup(tmp_path, enabled=True)
    child = r"""
import os
import sys
from contextlib import contextmanager
from backend.risk.unified_portfolio_risk import UnifiedPortfolioRiskManager
from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger
from backend.trading.unified_pyramid_ledger import UnifiedPortfolioPyramidLedger

ledger = UnifiedPaperPortfolioLedger(
    sys.argv[1], clock_ms=lambda: 1_800_000_000_000,
)
original_transaction = ledger._transaction
@contextmanager
def commit_then_exit():
    with original_transaction() as db:
        yield db
    os._exit(81)
ledger._transaction = commit_then_exit
pyramid = UnifiedPortfolioPyramidLedger(
    ledger, feature_enabled=True, risk_manager=UnifiedPortfolioRiskManager(),
    clock_ms=lambda: 1_800_000_000_000,
)
pyramid.apply_add_fill(
    position_id="btc-position", intent_id="intent-1",
    intent_complete=True, event_id="pyr-event-1", fill_id="pyr-fill-1",
    quantity=0.1, price=110, mark_price=110,
    mark_time_ms=1_800_000_000_000, proposed_stop_price=100.5,
    fee_quote=0.01, accrued_costs_quote=0.01,
    margin_increment_base=11, account_equity_base=200,
    expected_version=0, portfolio_snapshot_id="snap-1",
    now_ms=1_800_000_000_000,
)
"""
    environment = os.environ.copy()
    environment["TRADING_MODE"] = "paper"
    environment["LIVE_TRADING_ENABLED"] = "false"
    result = subprocess.run(
        [sys.executable, "-c", child, ledger.database_path],
        cwd=Path(__file__).resolve().parents[1],
        env=environment, capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 81, result.stderr

    reopened_ledger = UnifiedPaperPortfolioLedger(
        ledger.database_path, clock_ms=lambda: 1_800_000_000_000,
    )
    reopened = UnifiedPortfolioPyramidLedger(
        reopened_ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: 1_800_000_000_000,
    )
    assert reopened.get_position("btc-position")["version"] == 1
    replay = reopened.apply_add_fill(**_fill())
    assert replay["status"] == "duplicate"
    assert reopened.get_position("btc-position")["version"] == 1



def test_non_usdt_position_refresh_requires_fresh_fx_and_updates_atomically(tmp_path):
    from decimal import Decimal

    clock = 1_800_000_000_000
    ledger = UnifiedPaperPortfolioLedger(
        tmp_path / "eur.sqlite3", clock_ms=lambda: clock,
    )
    with ledger._transaction() as db:
        ledger._write_cash(db, "EUR", Decimal("200"), Decimal("0"))
    ledger.reserve_cash(
        "eur-reserve-event", reservation_id="eur-margin",
        asset_class="crypto", currency="EUR", amount="100",
    )
    risk = _risk_position()
    risk.update({
        "symbol": "ETHEUR", "quote_currency": "EUR",
        "quote_to_base_rate": 1.1, "fx_timestamp_ms": clock,
        "notional_base": 110.0, "margin_required_base": 110.0,
        "stop_risk_base": 0.55,
    })
    pyramid = UnifiedPortfolioPyramidLedger(
        ledger, feature_enabled=True,
        risk_manager=UnifiedPortfolioRiskManager(),
        clock_ms=lambda: clock,
    )
    pyramid.register_position(
        position_id="eth-position", reservation_id="eur-margin",
        risk_position=risk, quantity=1, entry_price=100,
        mark_price=100, stop_price=99.5,
    )
    later = clock + 6_000
    stale_fx = pyramid.refresh_position_mark(
        position_id="eth-position", event_id="eur-mark-stale-fx",
        mark_price=101, mark_time_ms=later, expected_version=0,
        quote_to_base_rate=1.2, fx_timestamp_ms=clock, now_ms=later,
    )
    assert stale_fx["reason"] == "stale_or_missing_fx_mark"
    refreshed = pyramid.refresh_position_mark(
        position_id="eth-position", event_id="eur-mark-fresh-fx",
        mark_price=101, mark_time_ms=later, expected_version=0,
        quote_to_base_rate=1.2, fx_timestamp_ms=later, now_ms=later,
    )
    assert refreshed["status"] == "success"
    assert refreshed["position"]["risk_position"]["fx_timestamp_ms"] == later
    assert refreshed["position"]["risk_position"]["quote_to_base_rate"] == pytest.approx(1.2)



def _prepare_paper_order_on_shared_ledger(database_path):
    store = PaperOrderStateStore(database_path)
    store.save_account_snapshot(
        "paper-main",
        {"balance": 200.0, "position": {"position_id": "btc-position",
         "entry_order_id": "pyramid-order"}, "history": []},
        expected_version=0,
    )
    store.register_order_with_intent(
        "pyramid-order", "BTCUSDT", "BUY", 0.1,
        account_key="paper-main",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 100.5, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
            "pyramid_add": True, "position_identity": "btc-position",
            "pyramid_intent_id": "intent-1",
        },
        created_at=1,
    )
    store.apply_event(
        "pyramid-order", event_id="pyramid-order:submitted",
        status="SUBMITTED", expected_version=0, event_time=2,
    )
    return store


def test_paper_order_account_and_pyramid_fill_share_one_sqlite_transaction(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    store = _prepare_paper_order_on_shared_ledger(ledger.database_path)
    unified_fill = _fill(
        event_id="paper-pyramid-fill", fill_id="paper-pyramid-fill",
    )
    result = store.commit_account_partial_fill(
        "paper-main",
        {"balance": 199.99, "position": {"position_id": "btc-position",
         "entry_order_id": "pyramid-order", "quantity": 1.1}, "history": []},
        expected_account_version=1, order_id="pyramid-order",
        expected_order_version=1, fill_quantity=0.1, fill_price=110,
        event_id="paper-pyramid-fill", event_time=1_800_000_000,
        unified_pyramid_ledger=pyramid, unified_pyramid_fill=unified_fill,
    )
    assert result["order"].status == "FILLED"
    assert result["unified_pyramid"]["status"] == "success"
    assert store.load_account_snapshot("paper-main")["version"] == 2
    assert pyramid.get_position("btc-position")["version"] == 1
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "199.99"
    conflicting_fill = dict(unified_fill, accrued_costs_quote=0.02)
    with pytest.raises(ValueError, match="不同账户增量成交内容"):
        store.commit_account_partial_fill(
            "paper-main",
            {"balance": 199.99, "position": {"position_id": "btc-position",
             "entry_order_id": "pyramid-order", "quantity": 1.1}, "history": []},
            expected_account_version=1, order_id="pyramid-order",
            expected_order_version=1, fill_quantity=0.1, fill_price=110,
            event_id="paper-pyramid-fill", event_time=3,
            unified_pyramid_ledger=pyramid, unified_pyramid_fill=conflicting_fill,
        )


def test_failed_pyramid_risk_check_rolls_back_paper_order_and_account_fill(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    store = _prepare_paper_order_on_shared_ledger(ledger.database_path)
    before_cash = ledger.snapshot()
    unified_fill = _fill(
        event_id="paper-pyramid-blocked", fill_id="paper-pyramid-blocked",
        portfolio_snapshot_id="missing-snapshot",
    )
    with pytest.raises(RuntimeError, match="unified portfolio pyramid fill rejected"):
        store.commit_account_partial_fill(
            "paper-main",
            {"balance": 199.99, "position": {"position_id": "btc-position",
             "entry_order_id": "pyramid-order", "quantity": 1.1}, "history": []},
            expected_account_version=1, order_id="pyramid-order",
            expected_order_version=1, fill_quantity=0.1, fill_price=110,
            event_id="paper-pyramid-blocked", event_time=1_800_000_000,
            unified_pyramid_ledger=pyramid, unified_pyramid_fill=unified_fill,
        )
    assert store.load_account_snapshot("paper-main")["version"] == 1
    order = store.get_order("pyramid-order")
    assert order.status == "SUBMITTED"
    assert order.filled_quantity == 0
    assert pyramid.get_position("btc-position")["version"] == 0
    assert ledger.snapshot() == before_cash



def test_caller_cannot_inflate_equity_above_unified_cash_and_mark_to_market(tmp_path):
    ledger, pyramid = _setup(tmp_path, enabled=True)
    result = pyramid.apply_add_fill(**_fill(account_equity_base=1_000_000_000))
    assert result["status"] == "success"
    assert result["portfolio_account_values"]["cash_base"] == pytest.approx(200)
    assert result["portfolio_account_values"]["unrealized_pnl_base"] == pytest.approx(10)
    assert result["portfolio_account_values"]["effective_equity_base"] == pytest.approx(210)
