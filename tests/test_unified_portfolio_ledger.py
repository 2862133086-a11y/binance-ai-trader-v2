"""Tests for the single-account multi-currency paper cash ledger."""
from decimal import Decimal

import pytest

from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger


def ledger(tmp_path, *, clock=100_000):
    return UnifiedPaperPortfolioLedger(
        tmp_path / "portfolio.sqlite3",
        clock_ms=lambda: clock,
    )


def test_initial_capital_is_one_200_usdt_account_and_no_usd(tmp_path):
    account = ledger(tmp_path)
    state = account.snapshot()
    assert state["account_id"] == "paper-main"
    assert state["cash"] == {
        "USDT": {"balance": "200", "reserved": "0", "available": "200"}
    }
    assert state["paper_only"] is True


def test_rejects_second_account_identity_for_same_database(tmp_path):
    ledger(tmp_path)
    with pytest.raises(ValueError, match="different unified account"):
        UnifiedPaperPortfolioLedger(tmp_path / "portfolio.sqlite3", account_id="second")


def test_initial_capital_cannot_be_increased_or_changed(tmp_path):
    with pytest.raises(ValueError, match="200 USDT"):
        UnifiedPaperPortfolioLedger(tmp_path / "bad.sqlite3", initial_usdt="500")


def test_fx_conversion_records_rate_fee_and_distinct_currency_balances(tmp_path):
    account = ledger(tmp_path)
    result = account.convert_fx(
        "fx-1", from_currency="USDT", to_currency="USD",
        debit_amount="100", rate="0.99", fee_amount="0.5",
        quote_source="test-feed", quote_timestamp_ms=99_900,
    )
    assert result["status"] == "applied"
    assert result["credit_amount"] == "98.50"
    state = account.snapshot()["cash"]
    assert state["USDT"]["balance"] == "100"
    assert state["USD"]["balance"] == "98.50"


def test_fx_conversion_is_idempotent_and_conflicting_replay_rejected(tmp_path):
    account = ledger(tmp_path)
    kwargs = dict(
        from_currency="USDT", to_currency="USD", debit_amount="50",
        rate="1", fee_amount="1", quote_source="feed",
        quote_timestamp_ms=99_999,
    )
    assert account.convert_fx("fx-1", **kwargs)["status"] == "applied"
    assert account.convert_fx("fx-1", **kwargs)["status"] == "duplicate"
    with pytest.raises(ValueError, match="different payload"):
        account.convert_fx("fx-1", **{**kwargs, "debit_amount": "40"})
    assert account.snapshot()["cash"]["USDT"]["balance"] == "150"


def test_fx_rejects_stale_future_and_insufficient_quotes_or_cash(tmp_path):
    account = ledger(tmp_path)
    base = dict(
        from_currency="USDT", to_currency="USD", debit_amount="10",
        rate="1", quote_source="feed",
    )
    with pytest.raises(ValueError, match="stale"):
        account.convert_fx("stale", **base, quote_timestamp_ms=1)
    with pytest.raises(ValueError, match="future-dated"):
        account.convert_fx("future", **base, quote_timestamp_ms=100_001)
    with pytest.raises(ValueError, match="insufficient"):
        account.convert_fx(
            "too-much", **{**base, "debit_amount": "201"},
            quote_timestamp_ms=100_000,
        )


def test_reservations_are_asset_tagged_and_reduce_shared_available_cash(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "reserve-1", reservation_id="order-1",
        asset_class="us_equity_perp", currency="USDT", amount="80",
    )
    state = account.snapshot()
    assert state["cash"]["USDT"]["available"] == "120"
    assert state["reservations"][0]["asset_class"] == "us_equity_perp"
    with pytest.raises(ValueError, match="insufficient"):
        account.reserve_cash(
            "reserve-2", reservation_id="order-2",
            asset_class="crypto", currency="USDT", amount="121",
        )


def test_release_reservation_is_partial_and_idempotent(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "reserve-1", reservation_id="order-1",
        asset_class="crypto", currency="USDT", amount="80",
    )
    result = account.release_cash("release-1", reservation_id="order-1", amount="30")
    assert result["status"] == "released"
    assert account.snapshot()["cash"]["USDT"]["available"] == "150"
    assert account.release_cash(
        "release-1", reservation_id="order-1", amount="30"
    )["status"] == "duplicate"
    account.release_cash("release-2", reservation_id="order-1")
    assert account.snapshot()["cash"]["USDT"]["reserved"] == "0"


def test_stale_quote_does_not_change_balances(tmp_path):
    account = ledger(tmp_path)
    before = account.snapshot()
    with pytest.raises(ValueError):
        account.convert_fx(
            "fx-stale", from_currency="USDT", to_currency="USD",
            debit_amount="10", rate="1", quote_source="feed",
            quote_timestamp_ms=1,
        )
    assert account.snapshot() == before


def test_rejects_float_and_invalid_asset_class(tmp_path):
    account = ledger(tmp_path)
    with pytest.raises(ValueError, match="decimal string"):
        account.reserve_cash(
            "reserve-1", reservation_id="order-1",
            asset_class="crypto", currency="USDT", amount=1.25,
        )
    with pytest.raises(ValueError, match="asset_class"):
        account.reserve_cash(
            "reserve-2", reservation_id="order-2",
            asset_class="equities", currency="USD", amount=10,
        )



def test_fx_duplicate_remains_idempotent_after_quote_becomes_stale(tmp_path):
    now = [100_000]
    account = UnifiedPaperPortfolioLedger(
        tmp_path / "portfolio.sqlite3", clock_ms=lambda: now[0],
    )
    kwargs = dict(
        from_currency="USDT", to_currency="USD", debit_amount="25",
        rate="1", fee_amount="0", quote_source="feed",
        quote_timestamp_ms=100_000,
    )
    assert account.convert_fx("fx-stable", **kwargs)["status"] == "applied"
    now[0] = 200_000
    assert account.convert_fx("fx-stable", **kwargs)["status"] == "duplicate"
    assert account.snapshot()["cash"]["USDT"]["balance"] == "175"


def test_full_release_replay_is_idempotent_after_reservation_closes(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "reserve-1", reservation_id="order-1",
        asset_class="us_equity_perp", currency="USDT", amount="40",
    )
    assert account.release_cash(
        "release-all", reservation_id="order-1"
    )["status"] == "released"
    assert account.release_cash(
        "release-all", reservation_id="order-1"
    )["status"] == "duplicate"
    assert account.snapshot()["cash"]["USDT"]["available"] == "200"

def test_fill_consumes_reserved_cash_atomically_and_idempotently(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.db")
    ledger.reserve_cash(
        "reserve-1", reservation_id="order-1", asset_class="us_equity_perp",
        currency="USDT", amount="80",
    )
    first = ledger.consume_reserved_cash(
        "fill-event-1", reservation_id="order-1", amount="30", fill_id="fill-1",
    )
    assert first["status"] == "consumed"
    assert ledger.snapshot()["cash"]["USDT"] == {
        "balance": "170", "reserved": "50", "available": "120"
    }
    duplicate = ledger.consume_reserved_cash(
        "fill-event-1", reservation_id="order-1", amount="30", fill_id="fill-1",
    )
    assert duplicate["status"] == "duplicate"
    assert ledger.snapshot()["cash"]["USDT"]["balance"] == "170"
    ledger.consume_reserved_cash(
        "fill-event-2", reservation_id="order-1", amount="50", fill_id="fill-2",
    )
    assert ledger.snapshot()["cash"]["USDT"] == {
        "balance": "120", "reserved": "0", "available": "120"
    }


def test_fill_cannot_exceed_reservation_or_replay_event_with_changed_payload(tmp_path):
    ledger = UnifiedPaperPortfolioLedger(tmp_path / "portfolio.db")
    ledger.reserve_cash(
        "reserve-2", reservation_id="order-2", asset_class="crypto",
        currency="USDT", amount="25",
    )
    with pytest.raises(ValueError, match="exceeds remaining"):
        ledger.consume_reserved_cash(
            "fill-event-3", reservation_id="order-2", amount="26", fill_id="fill-3",
        )
    ledger.consume_reserved_cash(
        "fill-event-4", reservation_id="order-2", amount="10", fill_id="fill-4",
    )
    with pytest.raises(ValueError, match="different payload"):
        ledger.consume_reserved_cash(
            "fill-event-4", reservation_id="order-2", amount="11", fill_id="fill-4",
        )

def test_same_fill_id_cannot_consume_cash_twice_with_new_event_id(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "reserve-fill-unique", reservation_id="order-fill-unique",
        asset_class="us_equity_perp", currency="USDT", amount="60",
    )
    account.consume_reserved_cash(
        "fill-event-unique-1", reservation_id="order-fill-unique",
        amount="20", fill_id="venue-fill-123",
    )
    duplicate = account.consume_reserved_cash(
        "fill-event-unique-2", reservation_id="order-fill-unique",
        amount="20", fill_id="venue-fill-123",
    )
    assert duplicate["status"] == "duplicate"
    assert account.snapshot()["cash"]["USDT"] == {
        "balance": "180", "reserved": "40", "available": "140"
    }
    with pytest.raises(ValueError, match="different payload"):
        account.consume_reserved_cash(
            "fill-event-unique-3", reservation_id="order-fill-unique",
            amount="21", fill_id="venue-fill-123",
        )

def test_cash_flow_credits_and_debits_with_immutable_idempotent_audit(tmp_path):
    account = ledger(tmp_path)
    credit = account.apply_cash_flow(
        "funding-1", asset_class="crypto", currency="USDT",
        amount="2.5", flow_type="funding_income", reference_id="BTCUSDT:funding:1",
    )
    assert credit["status"] == "applied"
    assert account.snapshot()["cash"]["USDT"]["balance"] == "202.5"
    assert account.apply_cash_flow(
        "funding-1", asset_class="crypto", currency="USDT",
        amount="2.5", flow_type="funding_income", reference_id="BTCUSDT:funding:1",
    )["status"] == "duplicate"
    debit = account.apply_cash_flow(
        "fee-1", asset_class="crypto", currency="USDT",
        amount="-0.5", flow_type="trading_fee", reference_id="BTCUSDT:close:fee",
    )
    assert debit["status"] == "applied"
    assert account.snapshot()["cash"]["USDT"]["balance"] == "202.0"
    with pytest.raises(ValueError, match="different payload"):
        account.apply_cash_flow(
            "funding-1", asset_class="crypto", currency="USDT",
            amount="3", flow_type="funding_income", reference_id="BTCUSDT:funding:1",
        )


def test_cash_flow_cannot_spend_reserved_cash_or_create_negative_balance(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "reserve-cf", reservation_id="cf-order", asset_class="crypto",
        currency="USDT", amount="150",
    )
    with pytest.raises(ValueError, match="unreserved cash"):
        account.apply_cash_flow(
            "fee-too-large", asset_class="crypto", currency="USDT",
            amount="-51", flow_type="trading_fee", reference_id="fee-ref",
        )
    assert account.snapshot()["cash"]["USDT"] == {
        "balance": "200", "reserved": "150", "available": "50"
    }


def test_cash_flow_rejects_unknown_types_currencies_and_zero(tmp_path):
    account = ledger(tmp_path)
    base = dict(asset_class="crypto", currency="USDT", reference_id="ref")
    with pytest.raises(ValueError, match="unsupported"):
        account.apply_cash_flow(
            "bad-type", **base, amount="1", flow_type="margin_transfer",
        )
    with pytest.raises(ValueError, match="zero"):
        account.apply_cash_flow(
            "zero", **base, amount="0", flow_type="funding_income",
        )
    with pytest.raises(ValueError, match="asset_class"):
        account.apply_cash_flow(
            "bad-class", **{**base, "asset_class":"other"},
            amount="1", flow_type="funding_income",
        )

def test_arbitrage_pair_intent_and_leg_fills_are_atomic_and_fail_closed(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "pair-reserve", reservation_id="pair-reservation", asset_class="crypto",
        currency="USDT", amount="100",
    )
    assert account.create_arbitrage_pair(
        "pair-create", pair_id="arb-1", reservation_id="pair-reservation",
        symbol="BTCUSDT", max_leg_mismatch="0.01",
    )["status"] == "opening"
    first = account.record_arbitrage_leg_fill(
        "spot-fill-event", pair_id="arb-1", leg="spot",
        fill_id="spot-fill", notional="50", cash_consumption="50",
    )
    assert first["status"] == "opening"
    assert account.record_arbitrage_leg_fill(
        "spot-fill-event", pair_id="arb-1", leg="spot",
        fill_id="spot-fill", notional="50", cash_consumption="50",
    )["status"] == "duplicate"
    balanced = account.record_arbitrage_leg_fill(
        "perp-fill-event", pair_id="arb-1", leg="perpetual",
        fill_id="perp-fill", notional="50.2", cash_consumption="20",
    )
    assert balanced["status"] == "balanced"
    state = account.snapshot()
    assert state["cash"]["USDT"]["balance"] == "130"
    assert state["cash"]["USDT"]["reserved"] == "30"


def test_arbitrage_pair_flags_leg_mismatch_and_rejects_further_fills(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "pair-reserve", reservation_id="pair-reservation", asset_class="crypto",
        currency="USDT", amount="100",
    )
    account.create_arbitrage_pair(
        "pair-create", pair_id="arb-2", reservation_id="pair-reservation",
        symbol="ETHUSDT", max_leg_mismatch="0.01",
    )
    account.record_arbitrage_leg_fill(
        "spot-fill-event", pair_id="arb-2", leg="spot",
        fill_id="spot-fill", notional="50", cash_consumption="30",
    )
    result = account.record_arbitrage_leg_fill(
        "perp-fill-event", pair_id="arb-2", leg="perpetual",
        fill_id="perp-fill", notional="40", cash_consumption="20",
    )
    assert result["status"] == "imbalanced"
    with pytest.raises(ValueError, match="not accepting fills"):
        account.record_arbitrage_leg_fill(
            "late-fill-event", pair_id="arb-2", leg="spot",
            fill_id="late-fill", notional="1", cash_consumption="1",
        )


def test_arbitrage_pair_requires_open_reservation_and_stable_unique_ids(tmp_path):
    account = ledger(tmp_path)
    with pytest.raises(ValueError, match="open crypto reservation"):
        account.create_arbitrage_pair(
            "pair-create", pair_id="arb-3", reservation_id="missing",
            symbol="BTCUSDT",
        )



def test_cash_flow_can_be_traced_to_order_and_position(tmp_path):
    account = ledger(tmp_path)
    result = account.apply_cash_flow(
        "close-fee-1", asset_class="crypto", currency="USDT",
        amount="-0.25", flow_type="trading_fee",
        reference_id="BTCUSDT:close:fee",
        order_id="paper-order-42", position_id="paper-position-7",
    )
    assert result["status"] == "applied"
    event = account.get_event("close-fee-1")
    assert event["event_type"] == "cash_flow"
    assert event["payload"]["reference_id"] == "BTCUSDT:close:fee"
    assert event["payload"]["order_id"] == "paper-order-42"
    assert event["payload"]["position_id"] == "paper-position-7"
    assert event["paper_only"] is True


def test_cash_flow_optional_correlation_preserves_legacy_payload_shape(tmp_path):
    account = ledger(tmp_path)
    kwargs = dict(
        asset_class="crypto", currency="USDT", amount="-0.1",
        flow_type="trading_fee", reference_id="legacy-fee-ref",
    )
    assert account.apply_cash_flow("legacy-fee", **kwargs)["status"] == "applied"
    assert account.apply_cash_flow("legacy-fee", **kwargs)["status"] == "duplicate"
    payload = account.get_event("legacy-fee")["payload"]
    assert "order_id" not in payload
    assert "position_id" not in payload


@pytest.mark.parametrize("field,value", [
    ("order_id", ""),
    ("order_id", " " * 2),
    ("position_id", "x" * 129),
])
def test_cash_flow_rejects_invalid_correlation_ids(tmp_path, field, value):
    account = ledger(tmp_path)
    kwargs = dict(
        asset_class="crypto", currency="USDT", amount="-0.1",
        flow_type="trading_fee", reference_id="fee-ref", order_id=None,
        position_id=None,
    )
    kwargs[field] = value
    with pytest.raises(ValueError, match=field):
        account.apply_cash_flow("invalid-correlation", **kwargs)



def test_cross_store_reference_audit_accepts_account_owned_order_and_position(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    account = ledger(tmp_path)
    paper_store = PaperOrderStateStore(tmp_path / "portfolio.sqlite3")
    paper_store.save_account_snapshot(
        "paper-main",
        {"balance": 200.0, "position": {"position_id": "paper-position-linked"}, "history": []},
        expected_version=0,
    )
    paper_store.register_order_with_intent(
        "paper-order-linked", "BTCUSDT", "BUY", 0.1,
        account_key="paper-main",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    account.apply_cash_flow(
        "linked-cash-flow", asset_class="crypto", currency="USDT",
        amount="-0.1", flow_type="trading_fee", reference_id="execution-linked",
        order_id="paper-order-linked", position_id="paper-position-linked",
    )

    report = account.audit_paper_references(paper_store, account_key="paper-main")

    assert report["status"] == "healthy"
    assert report["cash_flow_events_checked"] == 1
    assert report["cross_database_atomicity"] is False
    assert report["same_database_file"] is True
    assert report["atomic_strategy_position_integration"] is False
    assert report["new_entries_allowed"] is False
    assert report["issues"] == []
    assert {item["code"] for item in report["integration_issues"]} == {
        "atomic_strategy_position_integration_missing",
    }


def test_cross_store_reference_audit_blocks_missing_or_foreign_order(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    account = ledger(tmp_path)
    paper_store = PaperOrderStateStore(tmp_path / "paper-orders.sqlite3")
    paper_store.save_account_snapshot(
        "paper-main", {"balance": 200.0, "position": None, "history": []},
        expected_version=0,
    )
    paper_store.register_order_with_intent(
        "foreign-order", "BTCUSDT", "BUY", 0.1,
        account_key="another-account",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
    )
    account.apply_cash_flow(
        "foreign-cash-flow", asset_class="crypto", currency="USDT",
        amount="-0.1", flow_type="trading_fee", reference_id="execution-foreign",
        order_id="foreign-order", position_id="missing-position",
    )

    report = account.audit_paper_references(paper_store, account_key="paper-main")

    assert report["status"] == "reconciliation_required"
    assert report["new_entries_allowed"] is False
    assert {item["code"] for item in report["issues"]} == {
        "cash_flow_order_reference_missing",
        "cash_flow_position_reference_missing",
    }
    assert {item["code"] for item in report["integration_issues"]} == {
        "paper_and_portfolio_ledgers_use_different_database_files",
        "atomic_strategy_position_integration_missing",
    }


def test_reserve_arbitrage_pair_is_atomic_and_idempotent(tmp_path):
    account = ledger(tmp_path)
    result = account.reserve_arbitrage_pair(
        "atomic-reserve-event", "atomic-pair-event",
        reservation_id="atomic-reservation", pair_id="atomic-pair",
        symbol="btcusdt", amount="80",
    )
    assert result["status"] == "opening"
    snapshot = account.snapshot()
    assert snapshot["cash"]["USDT"]["reserved"] == "80"
    assert account.get_arbitrage_pair("atomic-pair")["status"] == "opening"

    replay = account.reserve_arbitrage_pair(
        "atomic-reserve-event", "atomic-pair-event",
        reservation_id="atomic-reservation", pair_id="atomic-pair",
        symbol="BTCUSDT", amount="80",
    )
    assert replay["status"] == "duplicate"
    assert account.snapshot() == snapshot


def test_reserve_arbitrage_pair_failure_leaves_no_orphan_reservation(tmp_path):
    account = ledger(tmp_path)
    with pytest.raises(ValueError, match="insufficient available cash"):
        account.reserve_arbitrage_pair(
            "atomic-fail-reserve-event", "atomic-fail-pair-event",
            reservation_id="atomic-fail-reservation", pair_id="atomic-fail-pair",
            symbol="BTCUSDT", amount="201",
        )
    snapshot = account.snapshot()
    assert snapshot["cash"]["USDT"]["reserved"] == "0"
    assert snapshot["reservations"] == []
    assert account.list_open_arbitrage_pairs() == []


def test_reserved_cash_flow_debits_fee_buffer_atomically(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "fee-reserve-event", reservation_id="fee-reservation",
        asset_class="crypto", currency="USDT", amount="50",
    )
    result = account.apply_reserved_cash_flow(
        "fee-debit-event", reservation_id="fee-reservation",
        amount="-2.5", flow_type="trading_fee", reference_id="fee-execution",
    )
    assert result["status"] == "applied"
    state = account.snapshot()["cash"]["USDT"]
    assert state["balance"] == "197.5"
    assert state["reserved"] == "47.5"
    assert account.snapshot()["reservations"][0]["remaining"] == "47.5"
    assert account.audit_integrity()["status"] == "healthy"
    replay = account.apply_reserved_cash_flow(
        "fee-debit-event", reservation_id="fee-reservation",
        amount="-2.5", flow_type="trading_fee", reference_id="fee-execution",
    )
    assert replay["status"] == "duplicate"
    assert account.snapshot()["cash"]["USDT"]["balance"] == "197.5"


def test_reserved_cash_flow_cannot_exceed_reservation_or_use_positive_amount(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "fee-bound-reserve", reservation_id="fee-bound",
        asset_class="crypto", currency="USDT", amount="5",
    )
    before = account.snapshot()
    with pytest.raises(ValueError, match="exceeds reservation"):
        account.apply_reserved_cash_flow(
            "fee-too-large", reservation_id="fee-bound",
            amount="-6", flow_type="trading_fee", reference_id="too-large",
        )
    with pytest.raises(ValueError, match="negative debit"):
        account.apply_reserved_cash_flow(
            "fee-positive", reservation_id="fee-bound",
            amount="1", flow_type="trading_fee", reference_id="positive",
        )
    assert account.snapshot() == before


def test_partial_atomic_arbitrage_event_replay_requires_reconciliation(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "partial-reservation-event",
        reservation_id="partial-reservation",
        asset_class="crypto",
        currency="USDT",
        amount="40",
    )
    before = account.snapshot()
    with pytest.raises(ValueError, match="partial arbitrage reservation replay"):
        account.reserve_arbitrage_pair(
            "partial-reservation-event",
            "missing-pair-event",
            reservation_id="partial-reservation",
            pair_id="partial-pair",
            symbol="BTCUSDT",
            amount="40",
        )
    assert account.snapshot() == before
    assert account.list_open_arbitrage_pairs() == []


def test_arbitrage_pair_rejects_non_crypto_reservation(tmp_path):
    account = ledger(tmp_path)
    account.reserve_cash(
        "equity-reserve-event", reservation_id="equity-reservation",
        asset_class="us_equity_perp", currency="USDT", amount="50",
    )
    before = account.snapshot()
    with pytest.raises(ValueError, match="open crypto reservation"):
        account.create_arbitrage_pair(
            "equity-pair-event", pair_id="invalid-equity-pair",
            reservation_id="equity-reservation", symbol="AAPLUSDT",
        )
    assert account.snapshot() == before
    assert account.list_open_arbitrage_pairs() == []



def test_fresh_ledger_records_explicit_schema_version(tmp_path):
    account = ledger(tmp_path)
    with account._connect() as db:
        row = db.execute(
            "SELECT schema_version FROM portfolio_schema_meta WHERE singleton=1"
        ).fetchone()
    assert row["schema_version"] == 1


def test_unversioned_legacy_database_fails_closed_without_creating_new_account(tmp_path):
    import sqlite3

    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE paper_orders (order_id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO paper_orders(order_id) VALUES('legacy-order-1')")

    with pytest.raises(RuntimeError, match="unversioned portfolio database"):
        UnifiedPaperPortfolioLedger(path)

    with sqlite3.connect(path) as db:
        names = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "paper_orders" in names
        assert "portfolio_identity" not in names
        assert "portfolio_cash" not in names
        assert db.execute("SELECT COUNT(*) FROM paper_orders").fetchone()[0] == 1


def test_partial_schema_metadata_fails_closed(tmp_path):
    import sqlite3

    path = tmp_path / "partial.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE portfolio_schema_meta "
            "(singleton INTEGER PRIMARY KEY, schema_version INTEGER NOT NULL)"
        )
        db.execute(
            "CREATE TABLE portfolio_identity "
            "(singleton INTEGER PRIMARY KEY, account_id TEXT NOT NULL)"
        )

    with pytest.raises(RuntimeError, match="schema version is missing"):
        UnifiedPaperPortfolioLedger(path)


def test_versioned_but_incomplete_ledger_schema_fails_closed(tmp_path):
    import sqlite3

    path = tmp_path / "incomplete.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE portfolio_schema_meta "
            "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
            "schema_version INTEGER NOT NULL CHECK(schema_version=1))"
        )
        db.execute(
            "INSERT INTO portfolio_schema_meta(singleton,schema_version) VALUES(1,1)"
        )
        db.execute(
            "CREATE TABLE portfolio_identity "
            "(singleton INTEGER PRIMARY KEY, account_id TEXT NOT NULL)"
        )

    with pytest.raises(RuntimeError, match="versioned portfolio database is incomplete"):
        UnifiedPaperPortfolioLedger(path)

    with sqlite3.connect(path) as db:
        names = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "portfolio_cash" not in names



def test_versioned_ledger_with_missing_required_column_fails_closed(tmp_path):
    import sqlite3

    ledger(tmp_path)
    path = tmp_path / "portfolio.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "ALTER TABLE portfolio_cash RENAME COLUMN reserved TO legacy_reserved"
        )

    with pytest.raises(RuntimeError, match="incompatible tables"):
        UnifiedPaperPortfolioLedger(path)

    with sqlite3.connect(path) as db:
        columns = {
            row[1] for row in db.execute("PRAGMA table_info(portfolio_cash)")
        }
        assert "legacy_reserved" in columns
        assert "reserved" not in columns


def test_incompatible_schema_metadata_columns_fail_closed(tmp_path):
    import sqlite3

    path = tmp_path / "bad-meta.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE portfolio_schema_meta "
            "(singleton INTEGER PRIMARY KEY, wrong_version_column INTEGER NOT NULL)"
        )

    with pytest.raises(RuntimeError, match="metadata table is incompatible"):
        UnifiedPaperPortfolioLedger(path)


def test_unsupported_schema_version_fails_closed(tmp_path):
    import sqlite3

    path = tmp_path / "unsupported.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE portfolio_schema_meta "
            "(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
            "schema_version INTEGER NOT NULL CHECK(schema_version > 0))"
        )
        db.execute(
            "INSERT INTO portfolio_schema_meta(singleton,schema_version) VALUES(1,2)"
        )

    with pytest.raises(RuntimeError, match="schema version is missing or unsupported"):
        UnifiedPaperPortfolioLedger(path)
