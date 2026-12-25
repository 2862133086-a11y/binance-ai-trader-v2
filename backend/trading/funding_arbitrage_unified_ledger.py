"""Paper-only adapter from funding-arbitrage events to the unified portfolio ledger.

This adapter centralizes cash reservations and cash-flow events. It does not
claim to own the two-leg order state machine or atomically commit position
snapshots; those integrations remain fail-closed until separately implemented.
"""
from __future__ import annotations

from backend.trading.unified_portfolio_ledger import UnifiedPaperPortfolioLedger


class FundingArbitrageUnifiedLedger:
    """Route funding-arbitrage cash events into the one shared paper account."""

    ASSET_CLASS = "crypto"

    def __init__(self, ledger: UnifiedPaperPortfolioLedger, *, currency: str = "USDT"):
        if not isinstance(ledger, UnifiedPaperPortfolioLedger):
            raise ValueError("ledger must be a UnifiedPaperPortfolioLedger")
        if not isinstance(currency, str) or not currency or currency != currency.upper():
            raise ValueError("currency must be a non-empty uppercase code")
        self.ledger = ledger
        self.currency = currency

    @staticmethod
    def _identifier(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 128:
            raise ValueError(f"{field} must be a non-empty string of at most 128 chars")
        return value.strip()

    def get_execution_readiness(self):
        """Fail closed when the shared ledger cannot prove its cash invariants."""
        try:
            audit = self.ledger.audit_integrity()
        except Exception as exc:
            return {
                "status": "reconciliation_required",
                "new_entries_allowed": False,
                "issues": [{"code": "ledger_audit_failed", "reference": type(exc).__name__}],
                "read_only": True,
                "paper_only": True,
            }
        allowed = (
            isinstance(audit, dict)
            and audit.get("status") == "healthy"
            and audit.get("new_entries_allowed") is True
        )
        return {
            "status": "ready" if allowed else "reconciliation_required",
            "new_entries_allowed": allowed,
            "issues": audit.get("issues", []) if isinstance(audit, dict) else [
                {"code": "ledger_audit_invalid", "reference": "invalid_audit_result"}
            ],
            "read_only": True,
            "paper_only": True,
        }


    def reserve_pair_entry(
        self, *, reservation_event_id: str, pair_event_id: str,
        reservation_id: str, pair_id: str, symbol: str, amount,
        max_leg_mismatch="0.01",
    ):
        """Atomically reserve shared funds and create the durable pair intent."""
        readiness = self.get_execution_readiness()
        if not readiness["new_entries_allowed"]:
            raise RuntimeError("unified ledger reconciliation required; arbitrage entry blocked")
        return self.ledger.reserve_arbitrage_pair(
            self._identifier(reservation_event_id, "reservation_event_id"),
            self._identifier(pair_event_id, "pair_event_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            symbol=self._identifier(symbol, "symbol"),
            amount=amount,
            currency=self.currency,
            max_leg_mismatch=max_leg_mismatch,
        )

    def reserve_entry(self, *, event_id: str, reservation_id: str, amount):
        """Reserve shared account cash only after a healthy-ledger audit."""
        readiness = self.get_execution_readiness()
        if not readiness["new_entries_allowed"]:
            raise RuntimeError("unified ledger reconciliation required; arbitrage entry blocked")
        return self.ledger.reserve_cash(
            self._identifier(event_id, "event_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            asset_class=self.ASSET_CLASS,
            currency=self.currency,
            amount=amount,
        )

    def consume_fill(self, *, event_id: str, reservation_id: str, fill_id: str, amount):
        """Consume a simulated leg fill exactly once from the shared reservation."""
        return self.ledger.consume_reserved_cash(
            self._identifier(event_id, "event_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            fill_id=self._identifier(fill_id, "fill_id"),
            amount=amount,
        )

    def release_unfilled(self, *, event_id: str, reservation_id: str, amount=None):
        """Release unused reserved cash after a cancel/reject/reconciliation."""
        return self.ledger.release_cash(
            self._identifier(event_id, "event_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            amount=amount,
        )

    def create_pair(self, *, event_id: str, pair_id: str, reservation_id: str, symbol: str, max_leg_mismatch="0.01"):
        """Persist a paired-leg intent in the same SQLite ledger as shared cash."""
        return self.ledger.create_arbitrage_pair(
            self._identifier(event_id, "event_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            symbol=self._identifier(symbol, "symbol"),
            max_leg_mismatch=max_leg_mismatch,
        )

    def set_pair_direction(
        self, *, event_id: str, pair_id: str, strategy_direction: str,
    ):
        """Persist the actual spot/perpetual sides before recording fills."""
        return self.ledger.set_arbitrage_pair_metadata(
            self._identifier(event_id, "event_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            strategy_direction=strategy_direction,
        )

    def record_leg_fill(
        self, *, event_id: str, pair_id: str, leg: str, fill_id: str,
        notional, cash_consumption, quantity=None, average_price=None,
    ):
        """Persist a simulated fill; quantity and average price are required for safe close."""
        return self.ledger.record_arbitrage_leg_fill(
            self._identifier(event_id, "event_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            leg=leg,
            fill_id=self._identifier(fill_id, "fill_id"),
            notional=notional,
            cash_consumption=cash_consumption,
            quantity=quantity,
            average_price=average_price,
        )

    def list_open_pairs(self, *, limit: int = 100):
        """Recover every non-terminal pair from the shared durable ledger."""
        return self.ledger.list_open_arbitrage_pairs(limit=limit)

    def get_pair_state(self, *, pair_id: str):
        """Read durable paired-leg state after process restart."""
        return self.ledger.get_arbitrage_pair(
            self._identifier(pair_id, "pair_id"),
        )

    def close_pair(
        self, *, event_id: str, pair_id: str,
        spot_closed_quantity, perpetual_closed_quantity,
        cash_flows: list[dict],
    ):
        """Atomically close both recorded legs by verified base quantity."""
        return self.ledger.close_arbitrage_pair(
            self._identifier(event_id, "event_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            spot_closed_quantity=spot_closed_quantity,
            perpetual_closed_quantity=perpetual_closed_quantity,
            cash_flows=cash_flows,
        )

    def cancel_pair(self, *, event_id: str, pair_id: str, reason: str):
        """Cancel an incomplete pair and release only unfilled shared cash."""
        return self.ledger.cancel_arbitrage_pair(
            self._identifier(event_id, "event_id"),
            pair_id=self._identifier(pair_id, "pair_id"),
            reason=self._identifier(reason, "reason"),
        )

    def record_funding(
        self, *, event_id: str, funding_event_id: str, amount,
        position_id: str | None = None, pair_id: str | None = None,
    ):
        """Record a settled funding payment against its originating position."""
        return self._cash_flow(
            event_id=event_id,
            reference_id=funding_event_id,
            amount=amount,
            flow_type="funding_income",
            position_id=position_id,
            pair_id=pair_id,
        )

    def record_fee(
        self, *, event_id: str, execution_id: str, amount,
        order_id: str | None = None, position_id: str | None = None,
        pair_id: str | None = None,
    ):
        """Record a fee linked to the paper order and/or position that incurred it."""
        return self._cash_flow(
            event_id=event_id,
            reference_id=execution_id,
            amount=self._negative_amount(amount),
            flow_type="trading_fee",
            order_id=order_id,
            position_id=position_id,
            pair_id=pair_id,
        )


    def record_reserved_fee(
        self, *, event_id: str, reservation_id: str, execution_id: str,
        amount, order_id: str | None = None, position_id: str | None = None,
    ):
        """Debit an execution fee from the reserved fee buffer atomically."""
        return self.ledger.apply_reserved_cash_flow(
            self._identifier(event_id, "event_id"),
            reservation_id=self._identifier(reservation_id, "reservation_id"),
            amount=self._negative_amount(amount),
            flow_type="trading_fee",
            reference_id=self._identifier(execution_id, "execution_id"),
            order_id=order_id,
            position_id=position_id,
        )

    def record_borrow_cost(
        self, *, event_id: str, borrow_interval_id: str, amount,
        position_id: str | None = None, pair_id: str | None = None,
    ):
        """Record a borrow cost against the short leg's paper position."""
        return self._cash_flow(
            event_id=event_id,
            reference_id=borrow_interval_id,
            amount=self._negative_amount(amount),
            flow_type="borrow_cost",
            position_id=position_id,
            pair_id=pair_id,
        )

    def record_realized_pnl(
        self, *, event_id: str, close_id: str, amount,
        order_id: str | None = None, position_id: str | None = None,
        pair_id: str | None = None,
    ):
        """Record signed realized PnL linked to its close order and position."""
        return self._cash_flow(
            event_id=event_id,
            reference_id=close_id,
            amount=amount,
            flow_type="realized_pnl",
            order_id=order_id,
            position_id=position_id,
            pair_id=pair_id,
        )

    @staticmethod
    def _negative_amount(amount):
        from decimal import Decimal, InvalidOperation

        if isinstance(amount, bool) or not isinstance(amount, (str, int, Decimal)):
            raise ValueError("amount must be a decimal string, integer or Decimal")
        try:
            value = Decimal(str(amount))
        except (InvalidOperation, ValueError):
            raise ValueError("amount must be a finite decimal") from None
        if not value.is_finite() or value < 0:
            raise ValueError("cost amount must be finite and nonnegative")
        return str(-value)

    def _cash_flow(
        self, *, event_id, reference_id, amount, flow_type,
        order_id=None, position_id=None, pair_id=None,
    ):
        return self.ledger.apply_cash_flow(
            self._identifier(event_id, "event_id"),
            asset_class=self.ASSET_CLASS,
            currency=self.currency,
            amount=amount,
            flow_type=flow_type,
            reference_id=self._identifier(reference_id, "reference_id"),
            order_id=order_id,
            position_id=position_id,
            pair_id=pair_id,
        )

    def snapshot(self):
        """Return the unified account snapshot; no shadow strategy balance exists."""
        return self.ledger.snapshot()
