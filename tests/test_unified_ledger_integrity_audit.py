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
