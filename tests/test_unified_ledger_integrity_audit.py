"""Tests for the read-only unified ledger integrity audit."""

from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger


def test_integrity_audit_reports_healthy_account_without_mutating_state(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.reserve_cash(
        "reserve-audit", reservation_id="reservation-audit",
        asset_class="crypto", currency="USDT", amount="50",
    )
    before = ledger.snapshot()

    report = ledger.audit_integrity()

    assert report == {
        "status": "healthy",
        "account_id": "paper-main",
        "issue_count": 0,
        "issues": [],
        "read_only": True,
        "paper_only": True,
        "new_entries_allowed": True,
    }
    assert ledger.snapshot() == before


def test_integrity_audit_detects_cash_reservation_mismatch_and_blocks_entries(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.reserve_cash(
        "reserve-audit", reservation_id="reservation-audit",
        asset_class="crypto", currency="USDT", amount="50",
    )
    with ledger._transaction() as db:
        db.execute(
            "UPDATE portfolio_cash SET reserved='49' WHERE currency='USDT'"
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert report["new_entries_allowed"] is False
    assert {
        "code": "cash_reservation_total_mismatch",
        "reference": "USDT",
        "ledger_reserved": "49",
        "reservation_rows_total": "50",
    } in report["issues"]


def test_integrity_audit_detects_cancelled_arbitrage_pair_with_filled_exposure(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.reserve_cash(
        "reserve-pair", reservation_id="reservation-pair",
        asset_class="crypto", currency="USDT", amount="100",
    )
    ledger.create_arbitrage_pair(
        "pair-create", pair_id="pair-audit",
        reservation_id="reservation-pair", symbol="BTCUSDT",
        max_leg_mismatch="0.01",
    )
    with ledger._transaction() as db:
        db.execute(
            "UPDATE portfolio_arbitrage_pairs SET spot_filled='10',status='cancelled' "
            "WHERE pair_id='pair-audit'"
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert report["new_entries_allowed"] is False
    assert {
        "code": "cancelled_pair_has_exposure",
        "reference": "pair-audit",
    } in report["issues"]


def test_integrity_audit_reconciles_pair_counters_against_immutable_fill_events(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.reserve_cash(
        "reserve-pair", reservation_id="reservation-pair",
        asset_class="crypto", currency="USDT", amount="100",
    )
    ledger.create_arbitrage_pair(
        "pair-create", pair_id="pair-audit",
        reservation_id="reservation-pair", symbol="BTCUSDT",
        max_leg_mismatch="0.01",
    )
    ledger.record_arbitrage_leg_fill(
        "spot-fill-event", pair_id="pair-audit", leg="spot",
        fill_id="spot-fill", notional="10", cash_consumption="10",
    )
    ledger.record_arbitrage_leg_fill(
        "perp-fill-event", pair_id="pair-audit", leg="perpetual",
        fill_id="perp-fill", notional="10", cash_consumption="10",
    )

    healthy = ledger.audit_integrity()
    assert healthy["status"] == "healthy"

    with ledger._transaction() as db:
        db.execute(
            "UPDATE portfolio_arbitrage_pairs SET spot_filled='12' "
            "WHERE pair_id='pair-audit'"
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert report["new_entries_allowed"] is False
    mismatch = next(
        issue for issue in report["issues"]
        if issue["code"] == "arbitrage_pair_fill_totals_mismatch"
    )
    assert mismatch["stored_spot"] == "12"
    assert mismatch["observed_spot"] == "10"
    assert mismatch["stored_perpetual"] == "10"
    assert mismatch["observed_perpetual"] == "10"



def test_integrity_audit_detects_fill_event_linked_to_wrong_pair(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    for suffix in ("a", "b"):
        ledger.reserve_cash(
            f"reserve-{suffix}", reservation_id=f"reservation-{suffix}",
            asset_class="crypto", currency="USDT", amount="50",
        )
        ledger.create_arbitrage_pair(
            f"pair-create-{suffix}", pair_id=f"pair-{suffix}",
            reservation_id=f"reservation-{suffix}", symbol="BTCUSDT",
        )
    ledger.record_arbitrage_leg_fill(
        "fill-event-a", pair_id="pair-a", leg="spot",
        fill_id="fill-a", notional="10", cash_consumption="10",
    )
    with ledger._transaction() as db:
        db.execute(
            "UPDATE portfolio_fills SET reservation_id='reservation-b' WHERE fill_id='fill-a'"
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert {
        "code": "fill_event_payload_invalid",
        "reference": "fill-a",
    } in report["issues"]


def test_integrity_audit_detects_multiple_pairs_reusing_one_reservation(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.reserve_cash(
        "reserve-shared", reservation_id="reservation-shared",
        asset_class="crypto", currency="USDT", amount="100",
    )
    for suffix in ("a", "b"):
        ledger.create_arbitrage_pair(
            f"pair-create-{suffix}", pair_id=f"pair-{suffix}",
            reservation_id="reservation-shared", symbol="BTCUSDT",
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert {
        "code": "arbitrage_reservation_reused",
        "reference": "reservation-shared",
        "pair_ids": ["pair-a", "pair-b"],
    } in report["issues"]
    assert report["new_entries_allowed"] is False



def test_integrity_audit_validates_cash_flow_correlation_payloads(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    ledger.apply_cash_flow(
        "cash-flow-audit", asset_class="crypto", currency="USDT",
        amount="-0.25", flow_type="trading_fee", reference_id="execution-audit",
        order_id="paper-order-audit", position_id="paper-position-audit",
    )

    report = ledger.audit_integrity()

    assert report["status"] == "healthy"
    assert report["issue_count"] == 0


def test_integrity_audit_blocks_malformed_cash_flow_references(tmp_path):
    import json

    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3")
    payload = {
        "asset_class": "crypto", "currency": "USDT", "amount": "-0.1",
        "flow_type": "trading_fee", "reference_id": "fee-ref",
        "order_id": " ", "position_id": "paper-position",
    }
    with ledger._transaction() as db:
        db.execute(
            "INSERT INTO portfolio_events(event_id,event_type,payload_hash,payload_json,created_at_ms) "
            "VALUES(?,?,?,?,?)",
            ("malformed-cash-flow", "cash_flow", "fixture-hash",
             json.dumps(payload), 1),
        )

    report = ledger.audit_integrity()

    assert report["status"] == "reconciliation_required"
    assert report["new_entries_allowed"] is False
    assert {
        "code": "cash_flow_event_payload_invalid",
        "reference": "malformed-cash-flow",
    } in report["issues"]
