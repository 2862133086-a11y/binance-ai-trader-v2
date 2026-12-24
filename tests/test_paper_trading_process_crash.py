import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader


ACCOUNT_KEY = "process-crash-account"
ORDER_ID = "process-crash-open"


def prepare_submitted_open_order(database_path):
    store = PaperOrderStateStore(database_path)
    trader = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key=ACCOUNT_KEY,
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    store.register_order_with_intent(
        ORDER_ID,
        "BTCUSDT",
        "BUY",
        0.2,
        account_key=ACCOUNT_KEY,
        intent={
            "intent_type": "OPEN",
            "symbol": "BTCUSDT",
            "side": "long",
            "quantity": 0.2,
            "stop_loss": 95,
            "take_profit": None,
            "is_altcoin": False,
            "short_approved": False,
        },
        created_at=1,
    )
    store.apply_event(
        ORDER_ID,
        event_id=f"{ORDER_ID}:submitted",
        status="SUBMITTED",
        expected_version=0,
        event_time=2,
    )
    return store, trader


def run_crash_child(database_path, script):
    environment = os.environ.copy()
    environment["TRADING_MODE"] = "paper"
    environment["LIVE_TRADING_ENABLED"] = "false"
    return subprocess.run(
        [sys.executable, "-c", script, str(database_path)],
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_os_process_exit_after_durable_fill_commit_recovers_and_replays_once(tmp_path):
    database = tmp_path / "after-commit.sqlite3"
    prepare_submitted_open_order(database)
    child = r"""
import os
import sys
import time
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader

store = PaperOrderStateStore(sys.argv[1])
trader = PaperTrader(
    initial_balance=200,
    state_store=store,
    account_key="process-crash-account",
    fee_rate=0.001,
    slippage_rate=0.001,
)
commit = store.commit_account_partial_fill
def commit_then_kill(*args, **kwargs):
    commit(*args, **kwargs)
    os._exit(73)
store.commit_account_partial_fill = commit_then_kill
trader.apply_partial_open_fill(
    "process-crash-open", 0.05, 100,
    expected_order_version=1,
    event_id="os-kill-after-commit",
    stop_loss=95,
    event_time=time.time(),
)
"""
    result = run_crash_child(database, child)
    assert result.returncode == 73, result.stderr

    recovered_store = PaperOrderStateStore(database)
    recovered = PaperTrader(
        initial_balance=200,
        state_store=recovered_store,
        account_key=ACCOUNT_KEY,
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    order = recovered_store.get_order(ORDER_ID)
    assert order.status == "PARTIALLY_FILLED"
    assert order.filled_quantity == pytest.approx(0.05)
    assert recovered.position.quantity == pytest.approx(0.05)
    assert recovered.balance == pytest.approx(200 - 100.1 * 0.05 * 0.001)

    replay = recovered.apply_partial_open_fill(
        ORDER_ID, 0.05, 100,
        expected_order_version=1,
        event_id="os-kill-after-commit",
        stop_loss=95,
        event_time=time.time() + 1,
    )
    assert replay["status"] == "duplicate"
    assert recovered.position.quantity == pytest.approx(0.05)
    assert recovered_store.get_order(ORDER_ID).filled_quantity == pytest.approx(0.05)


def test_os_process_exit_inside_sqlite_transaction_rolls_back_all_fill_writes(tmp_path):
    database = tmp_path / "inside-transaction.sqlite3"
    original_store, original_trader = prepare_submitted_open_order(database)
    before = original_store.load_account_snapshot(ACCOUNT_KEY)
    assert original_trader.position is None

    child = r"""
import os
import sys
import time
from contextlib import contextmanager
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader

store = PaperOrderStateStore(sys.argv[1])
connect = store._connect
@contextmanager
def connect_with_kill_function():
    with connect() as db:
        db.create_function("kill_process_now", 0, lambda: os._exit(74))
        yield db
store._connect = connect_with_kill_function
with store._connect() as db:
    db.execute(
        "CREATE TRIGGER kill_during_partial_fill "
        "BEFORE INSERT ON paper_order_events "
        "WHEN NEW.event_id = 'os-kill-mid-transaction' "
        "BEGIN SELECT kill_process_now(); END"
    )
trader = PaperTrader(
    initial_balance=200,
    state_store=store,
    account_key="process-crash-account",
    fee_rate=0.001,
    slippage_rate=0.001,
)
trader.apply_partial_open_fill(
    "process-crash-open", 0.05, 100,
    expected_order_version=1,
    event_id="os-kill-mid-transaction",
    stop_loss=95,
    event_time=time.time(),
)
"""
    result = run_crash_child(database, child)
    assert result.returncode == 74, result.stderr

    recovered_store = PaperOrderStateStore(database)
    recovered = PaperTrader(
        initial_balance=200,
        state_store=recovered_store,
        account_key=ACCOUNT_KEY,
        fee_rate=0.001,
        slippage_rate=0.001,
    )
    order = recovered_store.get_order(ORDER_ID)
    after = recovered_store.load_account_snapshot(ACCOUNT_KEY)
    assert after == before
    assert order.status == "SUBMITTED"
    assert order.version == 1
    assert order.filled_quantity == 0
    assert recovered.position is None
    assert recovered.balance == pytest.approx(200)
    assert recovered_store.get_fill_event_replay(
        ACCOUNT_KEY, ORDER_ID, 0.05, 100.1, "os-kill-mid-transaction"
    ) is None


def test_os_process_exit_after_partial_close_commit_recovers_and_replays_once(tmp_path):
    from backend.trading.paper_trading_service import PaperTradingService
    from backend.trading.trading_engine import TradingEngine

    database = tmp_path / "partial-close-after-commit.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key=ACCOUNT_KEY,
        fee_rate=0,
        slippage_rate=0,
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader),
        order_state_store=store,
        account_key=ACCOUNT_KEY,
    )
    registered = service.register_partial_close_order(0.1)
    assert registered["status"] == "submitted"

    child = r"""
import os
import sys
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader
from backend.trading.paper_trading_service import PaperTradingService
from backend.trading.trading_engine import TradingEngine

store = PaperOrderStateStore(sys.argv[1])
trader = PaperTrader(
    initial_balance=200,
    state_store=store,
    account_key="process-crash-account",
    fee_rate=0,
    slippage_rate=0,
)
service = PaperTradingService(
    trading_engine=TradingEngine(paper_trader=trader),
    order_state_store=store,
    account_key="process-crash-account",
)
commit = store.commit_account_partial_fill
def commit_then_kill(*args, **kwargs):
    commit(*args, **kwargs)
    os._exit(75)
store.commit_account_partial_fill = commit_then_kill
service.apply_close_fill(
    sys.argv[2], 0.04, 110,
    expected_order_version=int(sys.argv[3]),
    event_id="os-kill-after-close-commit",
)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(database), registered["order_id"], str(registered["version"])],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "TRADING_MODE": "paper",
            "LIVE_TRADING_ENABLED": "false",
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 75, result.stderr

    recovered_store = PaperOrderStateStore(database)
    recovered_trader = PaperTrader(
        initial_balance=200,
        state_store=recovered_store,
        account_key=ACCOUNT_KEY,
        fee_rate=0,
        slippage_rate=0,
    )
    recovered_service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=recovered_trader),
        order_state_store=recovered_store,
        account_key=ACCOUNT_KEY,
    )
    order = recovered_store.get_order(registered["order_id"])
    assert order.status == "PARTIALLY_FILLED"
    assert order.filled_quantity == pytest.approx(0.04)
    assert recovered_trader.position.quantity == pytest.approx(0.06)
    assert recovered_trader.position.realized_quantity == pytest.approx(0.04)

    replay = recovered_service.apply_close_fill(
        registered["order_id"], 0.04, 110,
        expected_order_version=registered["version"],
        event_id="os-kill-after-close-commit",
    )
    assert replay["status"] == "duplicate"
    assert recovered_trader.position.quantity == pytest.approx(0.06)
    assert recovered_trader.position.realized_quantity == pytest.approx(0.04)
    assert recovered_store.get_order(registered["order_id"]).filled_quantity == pytest.approx(0.04)


def test_os_process_exit_inside_partial_close_transaction_rolls_back_position_and_order(tmp_path):
    from backend.trading.paper_trading_service import PaperTradingService
    from backend.trading.trading_engine import TradingEngine

    database = tmp_path / "partial-close-mid-transaction.sqlite3"
    store = PaperOrderStateStore(database)
    trader = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key=ACCOUNT_KEY,
        fee_rate=0,
        slippage_rate=0,
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    service = PaperTradingService(
        trading_engine=TradingEngine(paper_trader=trader),
        order_state_store=store,
        account_key=ACCOUNT_KEY,
    )
    registered = service.register_partial_close_order(0.1)
    before = store.load_account_snapshot(ACCOUNT_KEY)

    child = r"""
import os
import sys
from contextlib import contextmanager
from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import PaperTrader
from backend.trading.paper_trading_service import PaperTradingService
from backend.trading.trading_engine import TradingEngine

store = PaperOrderStateStore(sys.argv[1])
connect = store._connect
@contextmanager
def connect_with_kill_function():
    with connect() as db:
        db.create_function("kill_process_now", 0, lambda: os._exit(76))
        yield db
store._connect = connect_with_kill_function
with store._connect() as db:
    db.execute(
        "CREATE TRIGGER kill_during_partial_close "
        "BEFORE INSERT ON paper_order_events "
        "WHEN NEW.event_id = 'os-kill-mid-close-transaction' "
        "BEGIN SELECT kill_process_now(); END"
    )
trader = PaperTrader(
    initial_balance=200,
    state_store=store,
    account_key="process-crash-account",
    fee_rate=0,
    slippage_rate=0,
)
service = PaperTradingService(
    trading_engine=TradingEngine(paper_trader=trader),
    order_state_store=store,
    account_key="process-crash-account",
)
service.apply_close_fill(
    sys.argv[2], 0.04, 110,
    expected_order_version=int(sys.argv[3]),
    event_id="os-kill-mid-close-transaction",
)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(database), registered["order_id"], str(registered["version"])],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "TRADING_MODE": "paper",
            "LIVE_TRADING_ENABLED": "false",
        },
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    assert result.returncode == 76, result.stderr

    recovered_store = PaperOrderStateStore(database)
    recovered_trader = PaperTrader(
        initial_balance=200,
        state_store=recovered_store,
        account_key=ACCOUNT_KEY,
        fee_rate=0,
        slippage_rate=0,
    )
    order = recovered_store.get_order(registered["order_id"])
    assert recovered_store.load_account_snapshot(ACCOUNT_KEY) == before
    assert order.status == "SUBMITTED"
    assert order.version == registered["version"]
    assert order.filled_quantity == 0
    assert recovered_trader.position.quantity == pytest.approx(0.1)
    assert recovered_trader.position.realized_quantity == 0
    assert recovered_store.get_fill_event_replay(
        ACCOUNT_KEY, registered["order_id"], 0.04, 110,
        "os-kill-mid-close-transaction",
    ) is None
