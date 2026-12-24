import threading

from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader
from backend.trading.funding_arbitrage_paper_supervisor import (
    FundingArbitragePaperSupervisor,
)


class FakeRuntime:
    def __init__(self, trader, result=None, entered=None, release=None):
        self.paper_trader = trader
        self.result = result or {"status": "ok"}
        self.calls = 0
        self.entered = entered
        self.release = release
        self.stopped = False

    def run_once(self):
        self.calls += 1
        if self.entered is not None:
            self.entered.set()
        if self.release is not None:
            self.release.wait(2)
        return self.result

    def stop(self):
        self.stopped = True


def make_supervisor(trader, *, entry_result=None, lifecycle_result=None):
    entry = FakeRuntime(trader, entry_result)
    lifecycle = FakeRuntime(trader, lifecycle_result)
    supervisor = FundingArbitragePaperSupervisor(
        trader, entry, lifecycle, poll_interval_seconds=1
    )
    return supervisor, entry, lifecycle


def test_supervisor_routes_empty_account_to_entry_runtime_only():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    supervisor, entry, lifecycle = make_supervisor(trader)

    result = supervisor.run_once()

    assert result["route"] == "entry"
    assert result["result"]["status"] == "ok"
    assert entry.calls == 1
    assert lifecycle.calls == 0
    assert result["live_trading_enabled"] is False


def test_supervisor_routes_open_position_to_lifecycle_only():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = {"symbol": "BTCUSDT"}
    supervisor, entry, lifecycle = make_supervisor(
        trader, lifecycle_result={"status": "monitored"}
    )

    result = supervisor.run_once()

    assert result["route"] == "position_lifecycle"
    assert result["result"]["status"] == "monitored"
    assert entry.calls == 0
    assert lifecycle.calls == 1


def test_supervisor_rejects_cross_account_runtime_binding():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    other = FundingArbitragePaperTrader(initial_balance=200)
    try:
        FundingArbitragePaperSupervisor(
            trader,
            FakeRuntime(other),
            FakeRuntime(trader),
        )
    except ValueError as error:
        assert "同一个模拟账户" in str(error)
    else:
        raise AssertionError("must reject a runtime bound to another account")


def test_supervisor_blocks_concurrent_cycles():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    entered = threading.Event()
    release = threading.Event()
    entry = FakeRuntime(trader, entered=entered, release=release)
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(
        trader, entry, lifecycle, poll_interval_seconds=1
    )
    thread = threading.Thread(target=supervisor.run_once)
    thread.start()
    assert entered.wait(1)

    concurrent = supervisor.run_once()

    release.set()
    thread.join(2)
    assert concurrent["status"] == "busy"
    assert entry.calls == 1
    assert lifecycle.calls == 0


def test_supervisor_run_forever_supports_single_cycle_and_stop():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    supervisor, entry, lifecycle = make_supervisor(trader)

    result = supervisor.run_forever(max_cycles=1)

    assert result["status"] == "stopped"
    assert result["cycles"] == 1
    assert entry.calls == 1
    assert lifecycle.calls == 0

    supervisor.stop()
    assert supervisor.stop_event.is_set()
    assert entry.stopped is True
    assert lifecycle.stopped is True


def test_supervisor_fails_closed_on_invalid_account_snapshot():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.get_state = lambda: None
    supervisor, entry, lifecycle = make_supervisor(trader)

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert entry.calls == 0
    assert lifecycle.calls == 0
    assert supervisor.stop_event.is_set()
    assert entry.stopped is True
    assert lifecycle.stopped is True

def test_supervisor_enforces_persistent_reentry_cooldown_after_close():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.history.append({
        "closed_at_ms": 1_000,
        "close_reason": "risk_guard_exit",
    })
    trader.closed_trades = 1
    entry = FakeRuntime(trader)
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(
        trader,
        entry,
        lifecycle,
        poll_interval_seconds=300,
        reentry_cooldown_seconds=3600,
        clock=lambda: 2_000,
    )

    result = supervisor.run_once()

    assert result["status"] == "cooldown"
    assert result["cooldown_remaining_ms"] == 3_599_000
    assert entry.calls == 0
    assert lifecycle.calls == 0


def test_supervisor_allows_entry_after_reentry_cooldown_expires():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.history.append({"closed_at_ms": 1_000, "close_reason": "risk_guard_exit"})
    trader.closed_trades = 1
    entry = FakeRuntime(trader)
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(
        trader,
        entry,
        lifecycle,
        reentry_cooldown_seconds=3600,
        clock=lambda: 3_601_000,
    )

    result = supervisor.run_once()

    assert result["route"] == "entry"
    assert entry.calls == 1
    assert lifecycle.calls == 0


def test_supervisor_halts_on_invalid_close_record_instead_of_reentering():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.history.append({"close_reason": "risk_guard_exit"})
    trader.closed_trades = 1
    supervisor, entry, lifecycle = make_supervisor(trader)

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert result["automatic_retry_allowed"] is False
    assert supervisor.stop_event.is_set()
    assert entry.calls == 0
    assert lifecycle.calls == 0


def test_supervisor_halts_after_lifecycle_exit_failure():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = {"symbol": "BTCUSDT"}
    supervisor, entry, lifecycle = make_supervisor(
        trader,
        lifecycle_result={
            "status": "monitored",
            "risk": {"status": "exit_failed", "decision": "EXIT_REQUIRED"},
        },
    )

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert result["automatic_retry_allowed"] is False
    assert supervisor.stop_event.is_set()
    assert entry.calls == 0
    assert lifecycle.calls == 1
    assert entry.stopped is True
    assert lifecycle.stopped is True


def test_supervisor_halts_after_settlement_reconciliation_required():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.position = {"symbol": "BTCUSDT"}
    supervisor, entry, lifecycle = make_supervisor(
        trader,
        lifecycle_result={
            "status": "monitored",
            "settlement": {"status": "reconciliation_required"},
        },
    )

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert supervisor.stop_event.is_set()
    assert entry.calls == 0
    assert lifecycle.calls == 1


def test_supervisor_validates_position_poll_and_reentry_cooldown_bounds():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    entry = FakeRuntime(trader)
    lifecycle = FakeRuntime(trader)
    try:
        FundingArbitragePaperSupervisor(
            trader, entry, lifecycle, position_poll_interval_seconds=0
        )
    except ValueError:
        pass
    else:
        raise AssertionError("must reject zero position poll interval")
    try:
        FundingArbitragePaperSupervisor(
            trader, entry, lifecycle, reentry_cooldown_seconds=86_401
        )
    except ValueError:
        pass
    else:
        raise AssertionError("must reject excessive reentry cooldown")

def test_supervisor_stops_both_children_after_runtime_exception():
    trader = FundingArbitragePaperTrader(initial_balance=200)

    class RaisingRuntime(FakeRuntime):
        def run_once(self):
            self.calls += 1
            raise OSError("unknown child runtime outcome")

    entry = RaisingRuntime(trader)
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(trader, entry, lifecycle)

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert supervisor.stop_event.is_set()
    assert entry.stopped is True
    assert lifecycle.stopped is True
    assert lifecycle.calls == 0

def test_supervisor_halts_on_unresolved_partial_fill_unwind():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    entry = FakeRuntime(
        trader,
        result={"status": "emergency_unwind_accounting_failed"},
    )
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(trader, entry, lifecycle)

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert supervisor.stop_event.is_set()
    assert entry.calls == 1
    assert lifecycle.calls == 0

def test_supervisor_enforces_cooldown_after_persisted_emergency_unwind():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.execution_events.append({
        "type": "unhedged_emergency_unwind",
        "timestamp_ms": 1_000,
        "reason": "counterleg fill mismatch",
    })
    entry = FakeRuntime(trader)
    lifecycle = FakeRuntime(trader)
    supervisor = FundingArbitragePaperSupervisor(
        trader,
        entry,
        lifecycle,
        reentry_cooldown_seconds=3600,
        clock=lambda: 2_000,
    )

    result = supervisor.run_once()

    assert result["status"] == "cooldown"
    assert result["cooldown_remaining_ms"] == 3_599_000
    assert entry.calls == 0
    assert lifecycle.calls == 0


def test_supervisor_halts_on_malformed_emergency_unwind_timestamp():
    trader = FundingArbitragePaperTrader(initial_balance=200)
    trader.execution_events.append({
        "type": "unhedged_emergency_unwind",
        "reason": "counterleg fill mismatch",
    })
    supervisor, entry, lifecycle = make_supervisor(trader)

    result = supervisor.run_once()

    assert result["status"] == "reconciliation_required"
    assert supervisor.stop_event.is_set()
    assert entry.calls == 0
    assert lifecycle.calls == 0
