
import hashlib
import json
import math
import time

import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from dataclasses import asdict

from backend.trading.paper_order_state import PaperOrderStateStore
from backend.trading.paper_trader import (
    PaperTrader, Position, _reject_json_constant, _valid_number, _validate_json_values,
)


def _funding_event_payload_hash(
    account_key, symbol, funding_timestamp_ms, funding_rate,
    mark_price, signed_position_quantity, cashflow,
):
    normalized = {
        "account_key": account_key,
        "symbol": symbol,
        "funding_timestamp_ms": funding_timestamp_ms,
        "funding_rate": funding_rate,
        "mark_price": mark_price,
        "signed_position_quantity": signed_position_quantity,
        "cashflow": cashflow,
    }
    return hashlib.sha256(
        json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def test_initial_balance():
    trader = PaperTrader(initial_balance=200)

    assert trader.balance == 200
    assert trader.position is None


def test_open_position():
    trader = PaperTrader(initial_balance=200)

    position = trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    assert position.symbol == "BTCUSDT"
    assert position.side == "long"
    assert trader.position is not None


def test_single_position_limit():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="ETHUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_altcoin_position_limit():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="DOGEUSDT",
            side="long",
            quantity=0.2,
            entry_price=100,
            stop_loss=95,
            is_altcoin=True,
        )


def test_stop_loss_trigger():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.update_price(
        symbol="BTCUSDT",
        market_price=94,
    )

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert trader.position is None



def test_short_positions_are_disabled_by_default():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError, match="默认关闭做空"):
        trader.open_position(
            symbol="BTCUSDT",
            side="short",
            quantity=0.1,
            entry_price=100,
            stop_loss=105,
            short_approved=True,
        )

    assert trader.position is None

def test_short_position_open():
    trader = PaperTrader(initial_balance=200, allow_short=True)

    position = trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )

    assert position.side == "short"


def test_short_stop_loss_trigger():
    trader = PaperTrader(initial_balance=200, allow_short=True)

    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )

    result = trader.update_price(
        symbol="BTCUSDT",
        market_price=106,
    )

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert trader.position is None


@pytest.mark.parametrize(
    "side,stop_loss",
    [
        ("long", 100),
        ("long", 105),
        ("short", 100),
        ("short", 95),
    ],
)
def test_invalid_stop_loss_direction(side, stop_loss):
    trader = PaperTrader(initial_balance=200, allow_short=True)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side=side,
            quantity=0.1,
            entry_price=100,
            stop_loss=stop_loss,
            short_approved=True,
        )


def test_risk_limit_rejects_oversized_risk():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.2,
            entry_price=100,
            stop_loss=90,
        )

    assert trader.position is None


def test_altcoin_risk_limit():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="DOGEUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=90,
            is_altcoin=True,
        )

    assert trader.position is None


def test_close_position_records_fees_and_pnl():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.close_position(
        exit_price=110,
        reason="manual",
    )

    assert result["entry_fee"] > 0
    assert result["exit_fee"] > 0
    assert result["fees"] > 0
    assert result["entry_slippage"] > 0
    assert result["exit_slippage"] > 0
    assert result["net_pnl"] < result["gross_pnl"]
    assert trader.position is None
    assert len(trader.history) == 1


def test_close_position_updates_balance():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.close_position(exit_price=110)

    assert math.isclose(
        trader.balance,
        result["balance"],
        rel_tol=0,
        abs_tol=1e-8,
    )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_quantity(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=value,
            entry_price=100,
            stop_loss=95,
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_entry_price(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=value,
            stop_loss=95,
        )


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_open_position_rejects_invalid_stop_loss(value):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=value,
        )


@pytest.mark.parametrize(
    "side",
    [
        "LONG",
        "SHORT",
        "buy",
        "sell",
        "",
        None,
    ],
)
def test_open_position_rejects_invalid_side(side):
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side=side,
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_invalid_altcoin_flag():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
            is_altcoin=1,
        )


def test_update_price_ignores_other_symbol():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    result = trader.update_price(
        symbol="ETHUSDT",
        market_price=90,
    )

    assert result is None
    assert trader.position is not None


def test_invalid_exit_price_does_not_close_position():
    trader = PaperTrader(initial_balance=200)

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    with pytest.raises(ValueError):
        trader.close_position(exit_price=float("nan"))

    assert trader.position is not None


def test_close_without_position_rejected():
    trader = PaperTrader(initial_balance=200)

    with pytest.raises(ValueError):
        trader.close_position(exit_price=100)


def test_open_position_normalizes_symbol():
    trader = PaperTrader(initial_balance=200, allow_short=True)

    position = trader.open_position(
        symbol=" btcusdt ",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    assert position.symbol == "BTCUSDT"

@pytest.mark.parametrize(
    "side,stop_loss,approved",
    [
        ("long", 95, False),
        ("short", 105, True),
    ],
)
def test_position_sizer_quantity_passes_paper_trader_cost_audit(
    side,
    stop_loss,
    approved,
):
    from backend.risk.position_sizer import calculate_position_size

    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    sized = calculate_position_size(
        account_balance=trader.balance,
        entry_price=100,
        stop_loss=stop_loss,
        direction=side,
        fee_rate=trader.fee_rate,
        slippage_rate=trader.slippage_rate,
    )

    position = trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=sized["quantity"],
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    assert position.quantity == sized["quantity"]
    assert trader.position is position


@pytest.mark.parametrize(
    "side,stop_loss,approved",
    [
        ("long", 95, False),
        ("short", 105, True),
    ],
)
def test_paper_trader_cost_risk_matches_position_sizer(
    side,
    stop_loss,
    approved,
):
    from backend.risk.position_sizer import calculate_position_size

    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    sized = calculate_position_size(
        account_balance=trader.balance,
        entry_price=100,
        stop_loss=stop_loss,
        direction=side,
        fee_rate=trader.fee_rate,
        slippage_rate=trader.slippage_rate,
    )
    quantity = sized["quantity"]

    entry_execution = 100 * (
        1 + trader.slippage_rate if side == "long"
        else 1 - trader.slippage_rate
    )
    stop_execution = stop_loss * (
        1 - trader.slippage_rate if side == "long"
        else 1 + trader.slippage_rate
    )
    gross_risk = abs(entry_execution - stop_execution) * quantity
    total_costs = (
        entry_execution * quantity * trader.fee_rate
        + stop_execution * quantity * trader.fee_rate
    )

    expected_total_risk = gross_risk + total_costs

    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=quantity,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    assert expected_total_risk <= trader.initial_balance * (
        0.005 if side == "long" else 0.005
    ) + 1e-8

@pytest.mark.parametrize(
    "side,stop_loss,gap_price,approved,expected_exit",
    [
        ("long", 95, 80, False, 80 * (1 - 0.0005)),
        ("short", 105, 130, True, 130 * (1 + 0.0005)),
    ],
)
def test_gap_through_stop_closes_at_available_market_price(
    side,
    stop_loss,
    gap_price,
    approved,
    expected_exit,
):
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=0.001,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    result = trader.update_price("BTCUSDT", gap_price)

    assert result is not None
    assert result["reason"] == "stop_loss"
    assert result["exit_reference_price"] == gap_price
    assert result["exit_price"] == pytest.approx(expected_exit)
    assert result["net_pnl"] < 0
    assert trader.position is None
    assert len(trader.history) == 1


@pytest.mark.parametrize(
    "side,stop_loss,gap_price,approved",
    [
        ("long", 95, 80, False),
        ("short", 105, 130, True),
    ],
)
def test_maximum_configured_slippage_is_applied_to_gap_exit(
    side,
    stop_loss,
    gap_price,
    approved,
):
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0.01,
        slippage_rate=0.02,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=0.001,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    result = trader.update_price("BTCUSDT", gap_price)

    expected_exit = (
        gap_price * 0.98 if side == "long"
        else gap_price * 1.02
    )
    assert result["exit_price"] == pytest.approx(expected_exit)
    assert result["exit_slippage"] > 0
    assert result["fees"] == pytest.approx(
        result["entry_fee"] + result["exit_fee"]
    )
    assert result["net_pnl"] == pytest.approx(
        result["gross_pnl"] - result["fees"]
    )


@pytest.mark.parametrize(
    "market_price",
    [
        True,
        False,
        0,
        -1,
        float("nan"),
        float("inf"),
        float("-inf"),
        pytest.param(10**10000, id="extremely_large_integer"),
    ],
)
def test_invalid_market_price_preserves_open_position(market_price):
    trader = PaperTrader(initial_balance=200, allow_short=True)
    position = trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.001,
        entry_price=100,
        stop_loss=95,
    )
    balance_before = trader.balance

    with pytest.raises(ValueError):
        trader.update_price("BTCUSDT", market_price)

    assert trader.position is position
    assert trader.balance == balance_before
    assert trader.history == []

@pytest.mark.parametrize(
    "side,stop_loss,exit_reference,approved",
    [
        ("long", 95, 110, False),
        ("short", 105, 90, True),
    ],
)
def test_long_and_short_balance_reconciliation(
    side,
    stop_loss,
    exit_reference,
    approved,
):
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    quantity = 0.001
    position = trader.open_position(
        symbol="BTCUSDT",
        side=side,
        quantity=quantity,
        entry_price=100,
        stop_loss=stop_loss,
        short_approved=approved,
    )

    entry_balance = trader.balance
    result = trader.close_position(exit_reference)

    expected_exit = (
        exit_reference * (1 - trader.slippage_rate)
        if side == "long"
        else exit_reference * (1 + trader.slippage_rate)
    )
    expected_gross = (
        (expected_exit - position.entry_price) * quantity
        if side == "long"
        else (position.entry_price - expected_exit) * quantity
    )
    expected_exit_fee = expected_exit * quantity * trader.fee_rate
    expected_balance = entry_balance + expected_gross - expected_exit_fee

    assert result["gross_pnl"] == pytest.approx(expected_gross)
    # 交易历史字段按 8 位小数保存，比较时采用相同精度。
    assert result["exit_fee"] == pytest.approx(round(expected_exit_fee, 8))
    assert result["net_pnl"] == pytest.approx(
        expected_gross - position.entry_fee - expected_exit_fee
    )
    assert trader.balance == pytest.approx(expected_balance)
    assert result["balance"] == pytest.approx(expected_balance)
    assert trader.balance == pytest.approx(
        trader.initial_balance + result["net_pnl"]
    )


def test_failed_close_keeps_account_position_and_history_unchanged():
    trader = PaperTrader(initial_balance=200)
    position = trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.001,
        entry_price=100,
        stop_loss=95,
    )
    balance_before = trader.balance
    history_before = list(trader.history)

    with pytest.raises(ValueError):
        trader.close_position(float("inf"))

    assert trader.position is position
    assert trader.balance == balance_before
    assert trader.history == history_before


def test_paper_trader_blocks_new_positions_after_consecutive_losses():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        max_consecutive_losses=3,
    )

    for _ in range(3):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )
        trader.close_position(exit_price=90)

    assert trader.account_risk_manager.consecutive_losses == 3

    with pytest.raises(ValueError, match="连续亏损"):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_paper_trader_blocks_new_positions_at_daily_loss_limit():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        max_daily_loss_percent=0.02,
        max_consecutive_losses=10,
    )

    for _ in range(4):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )
        trader.close_position(exit_price=90)

    assert trader.account_risk_manager.daily_net_pnl == pytest.approx(-4)

    with pytest.raises(ValueError, match="每日风险上限"):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_paper_trader_restores_open_position_and_balance(tmp_path):
    state_file = tmp_path / "paper_account.json"
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_file=state_file,
    )

    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    restored = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_file=state_file,
    )

    assert restored.balance == trader.balance
    assert restored.position is not None
    assert restored.position.symbol == "BTCUSDT"
    assert restored.position.quantity == 0.1
    assert restored.position.take_profit == 110

    restored.close_position(exit_price=110)

    reloaded = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_file=state_file,
    )

    assert reloaded.position is None
    assert len(reloaded.history) == 1
    assert reloaded.balance == pytest.approx(restored.balance)


def test_paper_trader_persists_account_risk_halt(tmp_path):
    state_file = tmp_path / "paper_account.json"
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        max_consecutive_losses=2,
        state_file=state_file,
    )

    for _ in range(2):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )
        trader.close_position(exit_price=90)

    restored = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        max_consecutive_losses=2,
        state_file=state_file,
    )

    with pytest.raises(ValueError, match="连续亏损"):
        restored.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
        )


def test_paper_trader_rejects_corrupted_state_file(tmp_path):
    state_file = tmp_path / "paper_account.json"
    state_file.write_text("{invalid json", encoding="utf-8")

    with pytest.raises(ValueError, match="状态文件无法读取"):
        PaperTrader(state_file=state_file)


def test_paper_trader_rejects_state_with_different_fee_config(tmp_path):
    state_file = tmp_path / "paper_account.json"
    PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_file=state_file,
    )

    with pytest.raises(ValueError, match="fee_rate"):
        PaperTrader(
            initial_balance=200,
            fee_rate=0.001,
            slippage_rate=0,
            state_file=state_file,
        )


def test_long_position_closes_when_take_profit_is_reached():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = trader.update_price("BTCUSDT", 110)

    assert result["reason"] == "take_profit"
    assert result["exit_reference_price"] == 110
    assert trader.position is None


def test_short_position_closes_when_take_profit_is_reached():
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
        take_profit=90,
    )

    result = trader.update_price("BTCUSDT", 90)

    assert result["reason"] == "take_profit"
    assert result["exit_reference_price"] == 90
    assert trader.position is None


@pytest.mark.parametrize(
    "side,stop_loss,take_profit",
    [
        ("long", 95, 99),
        ("short", 105, 101),
    ],
)
def test_paper_trader_rejects_take_profit_on_wrong_side(
    side,
    stop_loss,
    take_profit,
):
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )

    with pytest.raises(ValueError, match="止盈"):
        trader.open_position(
            symbol="BTCUSDT",
            side=side,
            quantity=0.1,
            entry_price=100,
            stop_loss=stop_loss,
            take_profit=take_profit,
            short_approved=(side == "short"),
        )


def test_paper_trader_rejects_take_profit_crossed_by_entry_slippage():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0.01,
    )

    with pytest.raises(ValueError, match="滑点后的多单入场价"):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.1,
            entry_price=100,
            stop_loss=95,
            take_profit=100.5,
        )


def test_concurrent_open_requests_cannot_create_multiple_positions():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
    )
    barrier = Barrier(2)

    def attempt_open():
        barrier.wait()
        try:
            trader.open_position(
                symbol="BTCUSDT",
                side="long",
                quantity=0.1,
                entry_price=100,
                stop_loss=95,
            )
            return "opened"
        except ValueError:
            return "rejected"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: attempt_open(), range(2)))

    assert results.count("opened") == 1
    assert results.count("rejected") == 1
    assert trader.position is not None
    assert trader.balance == 200


def test_stop_loss_starts_reentry_cooldown(monkeypatch):
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        cooldown_seconds=60,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
        take_profit=110,
    )

    result = trader.update_price("BTCUSDT", 94)
    assert result["reason"] == "stop_loss"

    with pytest.raises(ValueError, match="止损后观察冷却期"):
        trader.open_position(
            symbol="BTCUSDT",
            side="short",
            quantity=0.1,
            entry_price=94,
            stop_loss=99,
            short_approved=True,
            take_profit=90,
        )


def test_stop_loss_cooldown_expires(monkeypatch):
    current_time = [1000.0]
    monkeypatch.setattr(
        "backend.trading.paper_trader.time.time",
        lambda: current_time[0],
    )
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        cooldown_seconds=60,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    trader.update_price("BTCUSDT", 94)

    current_time[0] = 1061.0
    position = trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.1,
        entry_price=94,
        stop_loss=99,
        short_approved=True,
        take_profit=90,
    )

    assert position.side == "short"


def test_stop_loss_cooldown_survives_restart(tmp_path):
    state_file = tmp_path / "paper_account.json"
    trader = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        cooldown_seconds=300,
        state_file=state_file,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    trader.update_price("BTCUSDT", 94)

    restored = PaperTrader(
        allow_short=True,
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        cooldown_seconds=300,
        state_file=state_file,
    )

    with pytest.raises(ValueError, match="止损后观察冷却期"):
        restored.open_position(
            symbol="BTCUSDT",
            side="short",
            quantity=0.1,
            entry_price=94,
            stop_loss=99,
            short_approved=True,
            take_profit=90,
        )


@pytest.mark.parametrize(
    "cooldown_seconds",
    [True, -1, 86401, float("nan")],
)
def test_paper_trader_rejects_invalid_cooldown(cooldown_seconds):
    with pytest.raises(ValueError, match="冷却时间"):
        PaperTrader(cooldown_seconds=cooldown_seconds)



@pytest.mark.parametrize(
    "field,value,error_message",
    [
        ("quantity", 1.0, "账户仓位上限"),
        ("entry_fee", 999.0, "成交价格或费用不一致"),
        ("entry_slippage", 999.0, "成交价格或费用不一致"),
    ],
)
def test_paper_trader_rejects_semantically_corrupted_position_state(
    tmp_path,
    field,
    value,
    error_message,
):
    state_file = tmp_path / "paper_account.json"
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
        state_file=state_file,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    payload = json.loads(state_file.read_text(encoding="utf-8"))
    payload["position"][field] = value
    if field == "quantity":
        payload["position"]["entry_fee"] = (
            payload["position"]["entry_price"] * value * 0.001
        )
        payload["position"]["entry_slippage"] = (
            abs(
                payload["position"]["entry_price"]
                - payload["position"]["entry_reference_price"]
            )
            * value
        )
        payload["balance"] = 200 - payload["position"]["entry_fee"]
    state_file.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=error_message):
        PaperTrader(
            initial_balance=200,
            fee_rate=0.001,
            slippage_rate=0.0005,
            state_file=state_file,
        )



@pytest.mark.parametrize(
    "mutation,error_message",
    [
        ("account_balance", "账户余额与交易历史"),
        ("trade_net_pnl", "盈亏或费用不一致"),
        ("trade_balance", "交易余额与历史盈亏"),
    ],
)
def test_paper_trader_rejects_balance_or_history_tampering(
    tmp_path,
    mutation,
    error_message,
):
    state_file = tmp_path / "paper_account.json"
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_file=state_file,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    trader.close_position(exit_price=110)

    payload = json.loads(state_file.read_text(encoding="utf-8"))
    if mutation == "account_balance":
        payload["balance"] += 1
    elif mutation == "trade_net_pnl":
        payload["history"][0]["net_pnl"] += 1
    else:
        payload["history"][0]["balance"] += 1

    state_file.write_text(
        json.dumps(payload),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=error_message):
        PaperTrader(
            initial_balance=200,
            fee_rate=0,
            slippage_rate=0,
            state_file=state_file,
        )


def test_allow_short_configuration_is_persisted_and_validated(tmp_path):
    state_file = tmp_path / "paper_account.json"
    PaperTrader(
        initial_balance=200,
        allow_short=True,
        state_file=state_file,
    )

    restored = PaperTrader(
        initial_balance=200,
        allow_short=True,
        state_file=state_file,
    )
    assert restored.allow_short is True

    with pytest.raises(ValueError, match="做空开关"):
        PaperTrader(
            initial_balance=200,
            allow_short=False,
            state_file=state_file,
        )


def test_allow_short_must_be_boolean():
    with pytest.raises(ValueError, match="allow_short"):
        PaperTrader(allow_short=1)


def test_extreme_short_gap_closes_position_and_records_negative_equity():
    trader = PaperTrader(
        initial_balance=200,
        allow_short=True,
        cooldown_seconds=0,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.18,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )

    result = trader.update_price("BTCUSDT", 2_000)

    assert result["reason"] == "stop_loss"
    assert result["balance"] < 0
    assert result["bankrupt"] is True
    assert trader.balance < 0
    assert trader.bankrupt is True
    assert trader.position is None
    with pytest.raises(ValueError, match="破产"):
        trader.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.01,
            entry_price=100,
            stop_loss=95,
        )


def test_negative_equity_gap_exit_persists_and_restores_bankruptcy(tmp_path):
    state_file = tmp_path / "paper-bankrupt.json"
    trader = PaperTrader(
        initial_balance=200,
        allow_short=True,
        cooldown_seconds=0,
        state_file=str(state_file),
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="short",
        quantity=0.18,
        entry_price=100,
        stop_loss=105,
        short_approved=True,
    )
    result = trader.update_price("BTCUSDT", 2_000)
    assert result["balance"] < 0
    assert result["bankrupt"] is True

    recovered = PaperTrader(
        initial_balance=200,
        allow_short=True,
        cooldown_seconds=0,
        state_file=str(state_file),
    )
    assert recovered.balance < 0
    assert recovered.bankrupt is True
    assert recovered.position is None
    assert len(recovered.history) == 1
    with pytest.raises(ValueError, match="破产"):
        recovered.open_position(
            symbol="BTCUSDT",
            side="long",
            quantity=0.01,
            entry_price=100,
            stop_loss=95,
        )



def test_paper_trader_commits_open_position_and_order_fill_atomically(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0,
        slippage_rate=0,
        state_store=store,
        account_key="paper-test",
    )
    store.register_order_with_intent(
        "atomic-open", "BTCUSDT", "BUY", 0.1,
        account_key="paper-test",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted = store.apply_event(
        "atomic-open", event_id="atomic-open:submitted",
        status="SUBMITTED", expected_version=0,
    )

    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
        paper_order_id="atomic-open",
        paper_order_version=submitted.version,
        paper_order_event_id="atomic-open:atomic-fill",
    )

    assert store.get_order("atomic-open").status == "FILLED"
    snapshot = store.load_account_snapshot("paper-test")
    assert snapshot["state"]["position"]["symbol"] == "BTCUSDT"
    assert snapshot["state"]["position"]["funding_ledger_version_at_open"] == 0
    assert snapshot["state"]["position"]["cumulative_funding_cashflow_at_open"] == "0"
    assert trader.position.funding_ledger_version_at_open == 0
    assert snapshot["version"] == 2
    assert [event["to_status"] for event in store.list_events("atomic-open")] == [
        "SUBMITTED", "FILLED"
    ]


def test_atomic_open_pauses_funding_ledger_when_funding_event_shares_fill_second(
    monkeypatch, tmp_path
):
    from backend.trading.paper_order_state import PaperOrderStateStore

    fixed_time = 1_800_000_000.5
    monkeypatch.setattr("backend.trading.paper_order_state.time.time", lambda: fixed_time)
    funding_timestamp_ms = 1_800_000_000_900
    event_id = (
        f"paper:funding-open-collision:binance:futures:funding:BTCUSDT:{funding_timestamp_ms}"
    )
    store = PaperOrderStateStore(tmp_path / "funding-open-collision.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-open-collision",
    )
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_events
               (event_id, account_key, symbol, funding_timestamp_ms, funding_rate,
                mark_price, signed_position_quantity, cashflow, payload_hash, created_at)
               VALUES (?, ?, 'BTCUSDT', ?, '0.001', '100', '0', '0', ?, ?)""",
            (event_id, "funding-open-collision",
             funding_timestamp_ms, _funding_event_payload_hash(
                  "funding-open-collision", "BTCUSDT", funding_timestamp_ms,
                  "0.001", "100", "0", "0",
              ), fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_entries
               (event_id, account_key, ledger_version, cumulative_cashflow, created_at)
               VALUES (?, ?, 1, '0', ?)""",
            (event_id, "funding-open-collision", fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_accounts
               (account_key, ledger_version, cumulative_cashflow, status, updated_at)
               VALUES (?, 1, '0', 'healthy', ?)""",
            ("funding-open-collision", fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_cursors
               (account_key, symbol, last_funding_timestamp_ms, status, updated_at)
               VALUES (?, 'BTCUSDT', ?, 'healthy', ?)""",
            ("funding-open-collision", funding_timestamp_ms, fixed_time),
        )
        db.commit()

    store.register_order_with_intent(
        "collision-open", "ETHUSDT", "BUY", 0.1,
        account_key="funding-open-collision",
        intent={
            "intent_type": "OPEN", "symbol": "ETHUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=fixed_time,
    )
    submitted = store.apply_event(
        "collision-open", event_id="collision-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "ETHUSDT", "long", 0.1, 100, 95,
        paper_order_id="collision-open",
        paper_order_version=submitted.version,
        paper_order_event_id="collision-open-fill",
    )
    assert store.get_order("collision-open").status == "FILLED"
    assert trader.position.funding_ledger_version_at_open is None
    assert store.get_funding_ledger_state("funding-open-collision")["status"] == (
        "reconciliation_required"
    )
    assert store.get_funding_cursor(
        "funding-open-collision", "BTCUSDT"
    )["status"] == "reconciliation_required"
    snapshot = store.load_account_snapshot("funding-open-collision")
    assert snapshot["state"]["funding_reconciliation_required"] is True


def test_funding_ledger_anchors_are_attached_to_atomic_open_and_final_close(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-anchors.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-anchors",
    )
    store.register_order_with_intent(
        "anchor-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-anchors",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    opened = store.apply_event(
        "anchor-open", event_id="anchor-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="anchor-open",
        paper_order_version=opened.version,
        paper_order_event_id="anchor-open-fill",
    )
    assert trader.position.funding_ledger_version_at_open == 0
    assert trader.position.cumulative_funding_cashflow_at_open == "0"
    assert trader.funding_reconciliation_required is False

    close = store.register_order_with_intent(
        "anchor-close", "BTCUSDT", "SELL", 0.1,
        account_key="funding-anchors",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        close.order_id, event_id="anchor-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position
    result = trader.apply_partial_close_fill(
        close.order_id, 0.1, 110,
        expected_order_version=submitted.version,
        event_id="anchor-close-fill",
    )
    assert result["status"] == "closed"
    assert trader.position is None
    assert len(trader.history) == 1
    trade = trader.history[0]
    assert trade["funding_ledger_version_at_open"] == 0
    assert trade["cumulative_funding_cashflow_at_open"] == "0"
    assert trade["funding_ledger_version_at_close"] == 0
    assert trade["cumulative_funding_cashflow_at_close"] == "0"
    assert trade["close_fill_event_id"] == "anchor-close-fill"
    assert trade["close_fill_time_basis"] == "paper_engine_event_time_seconds"
    canonical = store.load_account_snapshot("funding-anchors")
    assert canonical["state"]["history"] == trader.history


def test_funding_history_verifier_detects_late_backfilled_prefix_event(
    monkeypatch, tmp_path
):
    from backend.trading.paper_order_state import PaperOrderStateStore

    fixed_time = 1_800_000_000.5
    monkeypatch.setattr("backend.trading.paper_order_state.time.time", lambda: fixed_time)
    store = PaperOrderStateStore(tmp_path / "funding-late-backfill.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-late-backfill",
    )
    store.register_order_with_intent(
        "backfill-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-late-backfill",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=fixed_time,
    )
    submitted = store.apply_event(
        "backfill-open", event_id="backfill-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="backfill-open",
        paper_order_version=submitted.version,
        paper_order_event_id="backfill-open-fill",
    )
    assert trader.funding_reconciliation_required is False

    funding_timestamp_ms = 1_799_999_999_000
    event_id = (
        f"paper:funding-late-backfill:binance:futures:funding:BTCUSDT:{funding_timestamp_ms}"
    )
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_events
               (event_id, account_key, symbol, funding_timestamp_ms, funding_rate,
                mark_price, signed_position_quantity, cashflow, payload_hash, created_at)
               VALUES (?, ?, 'BTCUSDT', ?, '0.001', '100', '1', '-0.1', ?, ?)""",
            (event_id, "funding-late-backfill",
             funding_timestamp_ms, _funding_event_payload_hash(
                  "funding-late-backfill", "BTCUSDT", funding_timestamp_ms,
                  "0.001", "100", "1", "-0.1",
              ), fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_entries
               (event_id, account_key, ledger_version, cumulative_cashflow, created_at)
               VALUES (?, ?, 1, '-0.1', ?)""",
            (event_id, "funding-late-backfill", fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_accounts
               (account_key, ledger_version, cumulative_cashflow, status, updated_at)
               VALUES (?, 1, '-0.1', 'healthy', ?)""",
            ("funding-late-backfill", fixed_time),
        )
        db.execute(
            """INSERT INTO paper_funding_cursors
               (account_key, symbol, last_funding_timestamp_ms, status, updated_at)
               VALUES (?, 'BTCUSDT', ?, 'healthy', ?)""",
            ("funding-late-backfill", funding_timestamp_ms, fixed_time),
        )
        snapshot = db.execute(
            "SELECT payload_json FROM paper_account_snapshots WHERE account_key=?",
            ("funding-late-backfill",),
        ).fetchone()
        payload = json.loads(snapshot["payload_json"])
        payload["balance"] -= 0.1
        payload["account_risk"]["last_equity"] -= 0.1
        payload["account_risk"]["daily_net_pnl"] -= 0.1
        db.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            (json.dumps(payload, sort_keys=True), "funding-late-backfill"),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert store.get_funding_ledger_state("funding-late-backfill")["status"] == (
        "reconciliation_required"
    )


def test_paper_balance_and_closed_history_include_verified_funding_cashflow(
    monkeypatch, tmp_path
):
    from datetime import datetime, timezone

    from backend.trading.paper_order_state import PaperOrderStateStore

    clock = {"now": time.time()}

    class ClockDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock["now"], tz or timezone.utc)

    monkeypatch.setattr(
        "backend.trading.paper_order_state.time.time", lambda: clock["now"]
    )
    monkeypatch.setattr("backend.risk.account_risk.datetime", ClockDateTime)
    store = PaperOrderStateStore(tmp_path / "funding-balance.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-balance",
    )
    store.register_order_with_intent(
        "balance-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-balance",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=clock["now"],
    )
    submitted_open = store.apply_event(
        "balance-open", event_id="balance-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="balance-open",
        paper_order_version=submitted_open.version,
        paper_order_event_id="balance-open-fill",
    )

    funding_timestamp_ms = int(clock["now"] * 1000) + 60_000
    snapshot = store.load_account_snapshot("funding-balance")
    funding_state = dict(snapshot["state"])
    cashflow = 0.01
    risk_state = dict(funding_state["account_risk"])
    risk_state["last_equity"] += cashflow
    risk_state["daily_net_pnl"] += cashflow
    risk_state["last_equity_timestamp_ms"] = funding_timestamp_ms
    funding_state["balance"] += cashflow
    funding_state["account_risk"] = risk_state
    settled = store.commit_funding_settlement(
        "funding-balance",
        funding_state,
        expected_account_version=snapshot["version"],
        symbol="BTCUSDT",
        funding_timestamp_ms=funding_timestamp_ms,
        funding_rate="-0.001",
        mark_price="100",
        signed_position_quantity="0.1",
        expected_cursor_timestamp_ms=None,
    )
    assert settled["status"] == "success"
    clock["now"] = funding_timestamp_ms / 1000
    refreshed = trader.refresh_from_store()
    assert math.isclose(refreshed["balance"], 200.01, abs_tol=1e-9)
    assert refreshed["funding_reconciliation_required"] is False

    clock["now"] = funding_timestamp_ms / 1000 + 1
    close = store.register_order_with_intent(
        "balance-close", "BTCUSDT", "SELL", 0.1,
        account_key="funding-balance",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
        created_at=clock["now"],
    )
    submitted_close = store.apply_event(
        close.order_id, event_id="balance-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position
    trader.close_position(
        110, paper_order_id=close.order_id,
        paper_order_version=submitted_close.version,
        paper_order_event_id="balance-close-fill",
    )
    assert math.isclose(trader.balance, 201.01, abs_tol=1e-9)
    assert trader.history[0]["cumulative_funding_cashflow_at_close"] == "0.0100"
    assert math.isclose(trader.history[0]["balance"], 201.01, abs_tol=1e-9)
    assert trader.funding_reconciliation_required is False


def test_nonzero_funding_event_without_trade_history_pauses_account(tmp_path):
    import json

    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-without-history.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-without-history",
    )
    funding_timestamp_ms = int(time.time() * 1000) - 1000
    event_id = (
        f"paper:funding-without-history:binance:futures:funding:BTCUSDT:{funding_timestamp_ms}"
    )
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO paper_funding_events
               (event_id, account_key, symbol, funding_timestamp_ms, funding_rate,
                mark_price, signed_position_quantity, cashflow, payload_hash, created_at)
               VALUES (?, ?, 'BTCUSDT', ?, '0.001', '100', '1', '-0.1', ?, ?)""",
            (event_id, "funding-without-history",
             funding_timestamp_ms, _funding_event_payload_hash(
                  "funding-without-history", "BTCUSDT", funding_timestamp_ms,
                  "0.001", "100", "1", "-0.1",
              ), time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_entries
               (event_id, account_key, ledger_version, cumulative_cashflow, created_at)
               VALUES (?, ?, 1, '-0.1', ?)""",
            (event_id, "funding-without-history", time.time()),
        )
        db.execute(
            """INSERT INTO paper_funding_ledger_accounts
               (account_key, ledger_version, cumulative_cashflow, status, updated_at)
               VALUES (?, 1, '-0.1', 'healthy', ?)""",
            ("funding-without-history", time.time()),
        )
        snapshot = db.execute(
            "SELECT payload_json FROM paper_account_snapshots WHERE account_key=?",
            ("funding-without-history",),
        ).fetchone()
        payload = json.loads(snapshot["payload_json"])
        payload["balance"] -= 0.1
        db.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            (json.dumps(payload, sort_keys=True), "funding-without-history"),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert store.get_funding_ledger_state("funding-without-history")["status"] == (
        "reconciliation_required"
    )


def test_funding_history_prefix_tampering_pauses_paper_account(tmp_path):
    import json
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-anchor-tamper.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-anchor-tamper",
    )
    store.register_order_with_intent(
        "tamper-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-anchor-tamper",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted = store.apply_event(
        "tamper-open", event_id="tamper-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="tamper-open",
        paper_order_version=submitted.version,
        paper_order_event_id="tamper-open-fill",
    )
    assert trader.funding_reconciliation_required is False

    with store._connect() as db:
        snapshot = db.execute(
            "SELECT payload_json FROM paper_account_snapshots WHERE account_key=?",
            ("funding-anchor-tamper",),
        ).fetchone()
        payload = json.loads(snapshot["payload_json"])
        payload["position"]["cumulative_funding_cashflow_at_open"] = "0.1"
        db.execute(
            "UPDATE paper_account_snapshots SET payload_json=? WHERE account_key=?",
            (json.dumps(payload, sort_keys=True), "funding-anchor-tamper"),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert trader.funding_reconciliation_required is True
    assert store.get_funding_ledger_state("funding-anchor-tamper")["status"] == (
        "reconciliation_required"
    )


def test_funding_ledger_anchors_are_attached_to_atomic_full_close(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-full-close.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-full-close",
    )
    store.register_order_with_intent(
        "full-anchor-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-full-close",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    opened = store.apply_event(
        "full-anchor-open", event_id="full-anchor-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="full-anchor-open",
        paper_order_version=opened.version,
        paper_order_event_id="full-anchor-open-fill",
    )
    close = store.register_order_with_intent(
        "full-anchor-close", "BTCUSDT", "SELL", 0.1,
        account_key="funding-full-close",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        close.order_id, event_id="full-anchor-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    trade = trader.close_position(
        110, paper_order_id=close.order_id,
        paper_order_version=submitted.version,
        paper_order_event_id="full-anchor-close-fill",
    )
    assert trade["funding_ledger_version_at_open"] == 0
    canonical = store.load_account_snapshot("funding-full-close")
    assert canonical["state"]["history"][0]["funding_ledger_version_at_close"] == 0
    assert canonical["state"]["history"][0]["close_fill_event_id"] == "full-anchor-close-fill"
    assert trader.history == canonical["state"]["history"]
    assert trader.funding_reconciliation_required is False


def test_funding_history_replays_all_partial_close_fills_and_detects_missing_chunk(
    tmp_path,
):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-partial-close-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-partial-close-replay",
    )
    store.register_order_with_intent(
        "replay-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-partial-close-replay",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted_open = store.apply_event(
        "replay-open", event_id="replay-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="replay-open",
        paper_order_version=submitted_open.version,
        paper_order_event_id="replay-open-fill",
    )

    close = store.register_order_with_intent(
        "replay-close", "BTCUSDT", "SELL", 0.1,
        account_key="funding-partial-close-replay",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted_close = store.apply_event(
        close.order_id, event_id="replay-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    first = trader.apply_partial_close_fill(
        close.order_id, 0.04, 109,
        expected_order_version=submitted_close.version,
        event_id="replay-close-fill-1",
        event_time=time.time() + 1,
    )
    second = trader.apply_partial_close_fill(
        close.order_id, 0.06, 111,
        expected_order_version=first["order"].version,
        event_id="replay-close-fill-2",
        event_time=time.time() + 2,
    )
    assert second["status"] == "closed"
    assert trader.position is None
    assert math.isclose(trader.history[0]["exit_price"], 110.2, abs_tol=1e-8)
    assert math.isclose(trader.history[0]["gross_pnl"], 1.02, abs_tol=1e-8)
    assert trader.funding_reconciliation_required is False

    with store._connect() as db:
        db.execute("DROP TRIGGER paper_fill_evidence_no_delete")
        db.execute(
            "DELETE FROM paper_fill_evidence WHERE event_id=?",
            ("replay-close-fill-1",),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert store.get_funding_ledger_state("funding-partial-close-replay")["status"] == (
        "reconciliation_required"
    )


def test_funding_history_replays_all_partial_close_fills_and_detects_missing_chunk(
    tmp_path,
):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "funding-partial-close-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="funding-partial-close-replay",
    )
    store.register_order_with_intent(
        "replay-open", "BTCUSDT", "BUY", 0.1,
        account_key="funding-partial-close-replay",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted_open = store.apply_event(
        "replay-open", event_id="replay-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="replay-open",
        paper_order_version=submitted_open.version,
        paper_order_event_id="replay-open-fill",
    )

    close = store.register_order_with_intent(
        "replay-close", "BTCUSDT", "SELL", 0.1,
        account_key="funding-partial-close-replay",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted_close = store.apply_event(
        close.order_id, event_id="replay-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    first = trader.apply_partial_close_fill(
        close.order_id, 0.04, 109,
        expected_order_version=submitted_close.version,
        event_id="replay-close-fill-1",
        event_time=time.time() + 1,
    )
    second = trader.apply_partial_close_fill(
        close.order_id, 0.06, 111,
        expected_order_version=first["order"].version,
        event_id="replay-close-fill-2",
        event_time=time.time() + 2,
    )
    assert second["status"] == "closed"
    assert trader.position is None
    assert math.isclose(trader.history[0]["exit_price"], 110.2, abs_tol=1e-8)
    assert math.isclose(trader.history[0]["gross_pnl"], 1.02, abs_tol=1e-8)
    assert trader.funding_reconciliation_required is False

    with store._connect() as db:
        db.execute("DROP TRIGGER paper_fill_evidence_no_delete")
        db.execute(
            "DELETE FROM paper_fill_evidence WHERE event_id=?",
            ("replay-close-fill-1",),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert store.get_funding_ledger_state("funding-partial-close-replay")["status"] == (
        "reconciliation_required"
    )


def test_open_position_replays_partial_close_fills_and_detects_missing_evidence(
    tmp_path,
):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "open-position-close-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0,
        state_store=store, account_key="open-position-close-replay",
    )
    store.register_order_with_intent(
        "open-replay-open", "BTCUSDT", "BUY", 0.1,
        account_key="open-position-close-replay",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted_open = store.apply_event(
        "open-replay-open", event_id="open-replay-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="open-replay-open",
        paper_order_version=submitted_open.version,
        paper_order_event_id="open-replay-open-fill",
    )

    close = store.register_order_with_intent(
        "open-replay-close", "BTCUSDT", "SELL", 0.1,
        account_key="open-position-close-replay",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted_close = store.apply_event(
        close.order_id, event_id="open-replay-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    result = trader.apply_partial_close_fill(
        close.order_id, 0.04, 109,
        expected_order_version=submitted_close.version,
        event_id="open-replay-close-fill-1",
        event_time=time.time() + 1,
    )
    assert result["status"] == "partially_closed"
    assert trader.position is not None
    assert math.isclose(trader.position.realized_quantity, 0.04, abs_tol=1e-12)
    assert math.isclose(trader.position.realized_entry_fee, 0.004, abs_tol=1e-8)
    assert math.isclose(trader.position.realized_exit_fee, 0.00436, abs_tol=1e-8)
    assert trader.funding_reconciliation_required is False

    with store._connect() as db:
        db.execute("DROP TRIGGER paper_fill_evidence_no_delete")
        db.execute(
            "DELETE FROM paper_fill_evidence WHERE event_id=?",
            ("open-replay-close-fill-1",),
        )
        db.commit()

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is True
    assert store.get_funding_ledger_state("open-position-close-replay")["status"] == (
        "reconciliation_required"
    )


@pytest.mark.parametrize(
    ("signed_position_quantity", "expected_reconciliation"),
    [(0.06, False), (0.1, True)],
)
def test_funding_event_quantity_matches_replayed_partial_close_position(
    tmp_path, monkeypatch, signed_position_quantity, expected_reconciliation,
):
    from datetime import datetime, timezone

    from backend.trading.paper_order_state import PaperOrderStateStore

    clock = {"now": time.time()}

    class ClockDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock["now"], tz or timezone.utc)

    monkeypatch.setattr(
        "backend.trading.paper_order_state.time.time", lambda: clock["now"]
    )
    monkeypatch.setattr("backend.risk.account_risk.datetime", ClockDateTime)

    account_key = "funding-position-quantity-replay"
    store = PaperOrderStateStore(tmp_path / "funding-position-quantity-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0,
        state_store=store, account_key=account_key,
    )
    store.register_order_with_intent(
        "quantity-replay-open", "BTCUSDT", "BUY", 0.1,
        account_key=account_key,
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=clock["now"],
    )
    submitted_open = store.apply_event(
        "quantity-replay-open", event_id="quantity-replay-open-submit",
        status="SUBMITTED", expected_version=0,
    )
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, 95,
        paper_order_id="quantity-replay-open",
        paper_order_version=submitted_open.version,
        paper_order_event_id="quantity-replay-open-fill",
    )

    close = store.register_order_with_intent(
        "quantity-replay-close", "BTCUSDT", "SELL", 0.1,
        account_key=account_key,
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted_close = store.apply_event(
        close.order_id, event_id="quantity-replay-close-submit",
        status="SUBMITTED", expected_version=close.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": close.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position
    partial = trader.apply_partial_close_fill(
        close.order_id, 0.04, 109,
        expected_order_version=submitted_close.version,
        event_id="quantity-replay-close-fill",
        event_time=clock["now"] + 1,
    )
    assert partial["status"] == "partially_closed"

    snapshot = store.load_account_snapshot(account_key)
    state = json.loads(json.dumps(snapshot["state"]))
    funding_timestamp_ms = int((clock["now"] + 60) * 1000)
    cashflow = -0.001 * 100 * signed_position_quantity
    state["balance"] += cashflow
    risk = state["account_risk"]
    risk["last_equity"] += cashflow
    risk["daily_net_pnl"] += cashflow
    risk["last_equity_timestamp_ms"] = funding_timestamp_ms
    settlement = store.commit_funding_settlement(
        account_key,
        state,
        expected_account_version=snapshot["version"],
        symbol="BTCUSDT",
        funding_timestamp_ms=funding_timestamp_ms,
        funding_rate="0.001",
        mark_price="100",
        signed_position_quantity=str(signed_position_quantity),
        expected_cursor_timestamp_ms=None,
    )
    assert settlement["status"] == "success"
    clock["now"] = funding_timestamp_ms / 1000

    refreshed = trader.refresh_from_store()
    assert refreshed["funding_reconciliation_required"] is expected_reconciliation
    ledger = store.get_funding_ledger_state(account_key)
    assert ledger["status"] == (
        "reconciliation_required" if expected_reconciliation else "healthy"
    )


def test_paper_trader_atomic_open_failure_does_not_mutate_account_or_order(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="paper-test",
    )
    store.register_order_with_intent(
        "atomic-fail", "BTCUSDT", "BUY", 0.1,
        account_key="paper-test",
        intent={
            "intent_type": "OPEN", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "stop_loss": 95, "take_profit": None,
            "is_altcoin": False, "short_approved": False,
        },
        created_at=time.time(),
    )
    submitted = store.apply_event(
        "atomic-fail", event_id="atomic-fail:submitted",
        status="SUBMITTED", expected_version=0,
    )
    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        trader.open_position(
            symbol="BTCUSDT", side="long", quantity=0.1,
            entry_price=100, stop_loss=95,
            paper_order_id="atomic-fail",
            paper_order_version=submitted.version + 1,
            paper_order_event_id="atomic-fail:atomic-fill",
        )
    assert trader.position is None
    assert trader.balance == 200
    assert store.get_order("atomic-fail").status == "SUBMITTED"
    assert store.load_account_snapshot("paper-test")["version"] == 1


def test_sqlite_fill_commit_reloads_canonical_account_snapshot(monkeypatch, tmp_path):
    store = PaperOrderStateStore(tmp_path / "canonical-fill.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="canonical-fill",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 95)
    order = store.register_order_with_intent(
        "canonical-close", "BTCUSDT", "SELL", 0.1,
        account_key="canonical-fill",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="canonical-close-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": order.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    loaded = []
    original_load = trader._load_state

    def track_load(payload=None):
        if payload is not None:
            loaded.append(payload)
        return original_load(payload=payload)

    monkeypatch.setattr(trader, "_load_state", track_load)
    trader.apply_partial_close_fill(
        order.order_id, 0.1, 110,
        expected_order_version=submitted.version,
        event_id="canonical-close-fill",
    )

    canonical = store.load_account_snapshot("canonical-fill")
    assert canonical is not None
    assert loaded
    assert loaded[-1] == canonical["state"]
    assert trader.position is None
    assert len(trader.history) == 1
    assert trader.history == canonical["state"]["history"]
    assert trader.history[0]["funding_ledger_version_at_open"] is None
    assert trader.history[0]["cumulative_funding_cashflow_at_open"] is None
    assert trader.history[0].get("funding_ledger_version_at_close") is None
    assert trader.history[0].get("cumulative_funding_cashflow_at_close") is None
    assert trader.history[0].get("close_fill_event_id") is None
    assert store.get_funding_ledger_state("canonical-fill")["status"] == "reconciliation_required"
    assert trader._state_version == canonical["version"]


def test_paper_trader_restores_sqlite_account_snapshot(tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    path = tmp_path / "paper.sqlite3"
    store = PaperOrderStateStore(path)
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="paper-restart",
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    assert store.get_funding_ledger_state("paper-restart")["status"] == (
        "reconciliation_required"
    )
    assert trader.position.funding_ledger_version_at_open is None
    restored = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=PaperOrderStateStore(path), account_key="paper-restart",
    )
    assert restored.balance == trader.balance
    assert restored.position is not None
    assert restored.position.quantity == 0.1



def test_sqlite_close_persistence_failure_restores_risk_and_position(monkeypatch, tmp_path):
    from backend.trading.paper_order_state import PaperOrderStateStore

    store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="close-failure",
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    risk_before = trader.account_risk_manager.snapshot()
    balance_before = trader.balance
    position_before = trader.position
    original_save = store.save_account_snapshot

    def fail_save(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr(store, "save_account_snapshot", fail_save)
    with pytest.raises(RuntimeError, match="SQLite事务提交失败"):
        trader.close_position(exit_price=110, reason="manual")
    assert trader.balance == balance_before
    assert trader.position == position_before
    assert trader.history == []
    assert trader.account_risk_manager.snapshot() == risk_before
    monkeypatch.setattr(store, "save_account_snapshot", original_save)


def test_partial_close_fill_allocates_entry_costs_and_records_trade_only_at_final_fill(tmp_path):
    store = PaperOrderStateStore(tmp_path / "partial-close-trader.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=store, account_key="partial-close",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 99.9)
    initial_balance = trader.balance
    order = store.register_order_with_intent(
        "close-partial", "BTCUSDT", "SELL", 0.1,
        account_key="partial-close",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="close-partial-submit", status="SUBMITTED",
        expected_version=order.version,
    )
    position = trader.position
    trader._persist_state(position=Position(
        **{**asdict(position), "close_order_id": order.order_id}
    ))
    trader.position = Position(**{**asdict(position), "close_order_id": order.order_id})

    first = trader.apply_partial_close_fill(
        order.order_id, 0.04, 110,
        expected_order_version=submitted.version,
        event_id="close-partial-fill-1",
    )
    assert first["status"] == "partially_closed"
    assert math.isclose(trader.position.quantity, 0.06)
    assert len(trader.history) == 0
    assert math.isclose(
        trader.position.realized_entry_fee + trader.position.entry_fee,
        0.1 * trader.position.entry_price * trader.fee_rate,
        rel_tol=1e-8,
    )
    assert trader.balance > initial_balance

    second = trader.apply_partial_close_fill(
        order.order_id, 0.06, 112,
        expected_order_version=first["order"].version,
        event_id="close-partial-fill-2",
    )
    assert second["status"] == "closed"
    assert trader.position is None
    assert len(trader.history) == 1
    trade = trader.history[0]
    assert math.isclose(trade["quantity"], 0.1, rel_tol=1e-8)
    assert math.isclose(trade["entry_fee"], 0.1 * 100.1 * trader.fee_rate, rel_tol=1e-8)
    assert math.isclose(trade["exit_fee"], 0.04 * 110 * 0.999 * trader.fee_rate + 0.06 * 112 * 0.999 * trader.fee_rate, rel_tol=1e-8)
    assert math.isclose(trade["net_pnl"], trade["gross_pnl"] - trade["fees"], abs_tol=1e-8)
    restored = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=PaperOrderStateStore(store.database_path),
        account_key="partial-close",
    )
    assert restored.position is None
    assert math.isclose(restored.balance, trader.balance)


def test_partial_close_fill_replay_after_restart_does_not_double_count(tmp_path):
    store = PaperOrderStateStore(tmp_path / "partial-close-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=store, account_key="partial-close-replay",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 99.5)
    order = store.register_order_with_intent(
        "close-replay", "BTCUSDT", "SELL", 0.1,
        account_key="partial-close-replay",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="close-replay-submit", status="SUBMITTED",
        expected_version=order.version,
    )
    position = Position(**{**asdict(trader.position), "close_order_id": order.order_id})
    trader._persist_state(position=position)
    trader.position = position

    fill_event_time = max(time.time(), submitted.updated_at + 0.001)
    first = trader.apply_partial_close_fill(
        order.order_id, 0.04, 110,
        expected_order_version=submitted.version,
        event_id="close-replay-fill", event_time=fill_event_time,
    )
    assert first["status"] == "partially_closed"
    balance_after_fill = trader.balance
    remaining_after_fill = trader.position.quantity
    filled_after_fill = store.get_order(order.order_id).filled_quantity

    recovered = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=store, account_key="partial-close-replay",
    )
    replay = recovered.apply_partial_close_fill(
        order.order_id, 0.04, 110,
        expected_order_version=submitted.version,
        event_id="close-replay-fill", event_time=fill_event_time,
    )
    assert replay["status"] == "duplicate"
    assert recovered.balance == pytest.approx(balance_after_fill)
    assert recovered.position.quantity == pytest.approx(remaining_after_fill)
    assert store.get_order(order.order_id).filled_quantity == pytest.approx(filled_after_fill)
    assert recovered.position.realized_quantity == pytest.approx(0.04)



def _make_concurrent_partial_close_workers(tmp_path):
    store = PaperOrderStateStore(tmp_path / "concurrent-partial-close.sqlite3")
    first = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=store, account_key="concurrent-partial-close",
    )
    first.open_position("BTCUSDT", "long", 0.1, 100, 99.5)
    order = store.register_order_with_intent(
        "concurrent-close", "BTCUSDT", "SELL", 0.1,
        account_key="concurrent-partial-close",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": first.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="concurrent-close-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    position = Position(
        **{**asdict(first.position), "close_order_id": order.order_id}
    )
    first._persist_state(position=position)
    first.position = position
    second_store = PaperOrderStateStore(store.database_path)
    second = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=second_store, account_key="concurrent-partial-close",
    )
    return store, first, second_store, second, order, submitted


def _synchronize_close_fill_replay_checks(monkeypatch, first_store, second_store):
    barrier = Barrier(2)
    for store in (first_store, second_store):
        original = store.get_fill_event_replay

        def synchronized(*args, _original=original, **kwargs):
            result = _original(*args, **kwargs)
            barrier.wait(timeout=5)
            return result

        monkeypatch.setattr(store, "get_fill_event_replay", synchronized)


def test_concurrent_duplicate_partial_close_fill_reconciles_both_workers(tmp_path, monkeypatch):
    store, first, second_store, second, order, submitted = (
        _make_concurrent_partial_close_workers(tmp_path)
    )
    _synchronize_close_fill_replay_checks(monkeypatch, store, second_store)
    event_time = max(time.time(), submitted.updated_at + 0.001)

    def apply(trader):
        return trader.apply_partial_close_fill(
            order.order_id, 0.04, 110,
            expected_order_version=submitted.version,
            event_id="same-concurrent-close-fill",
            event_time=event_time,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(apply, (first, second)))

    assert sorted(result["status"] for result in results) == [
        "duplicate", "partially_closed"
    ]
    persisted = store.load_account_snapshot("concurrent-partial-close")
    persisted_position = persisted["state"]["position"]
    assert persisted_position["quantity"] == pytest.approx(0.06)
    assert persisted_position["realized_quantity"] == pytest.approx(0.04)
    assert store.get_order(order.order_id).filled_quantity == pytest.approx(0.04)
    assert first.position.quantity == pytest.approx(0.06)
    assert second.position.quantity == pytest.approx(0.06)
    assert first.balance == pytest.approx(second.balance)
    assert first.balance == pytest.approx(persisted["state"]["balance"])
    assert first.account_risk_manager.snapshot() == second.account_risk_manager.snapshot()


def test_concurrent_distinct_partial_close_fills_fail_closed_on_version_conflict(
    tmp_path, monkeypatch
):
    store, first, second_store, second, order, submitted = (
        _make_concurrent_partial_close_workers(tmp_path)
    )
    _synchronize_close_fill_replay_checks(monkeypatch, store, second_store)
    event_time = max(time.time(), submitted.updated_at + 0.001)

    def apply(trader, event_id):
        try:
            return trader.apply_partial_close_fill(
                order.order_id, 0.04, 110,
                expected_order_version=submitted.version,
                event_id=event_id,
                event_time=event_time,
            )
        except RuntimeError as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda pair: apply(*pair),
            ((first, "concurrent-close-fill-a"),
             (second, "concurrent-close-fill-b")),
        ))

    successes = [item for item in results if isinstance(item, dict)]
    conflicts = [item for item in results if isinstance(item, RuntimeError)]
    assert len(successes) == 1
    assert len(conflicts) == 1
    assert "版本冲突" in str(conflicts[0])
    persisted = store.load_account_snapshot("concurrent-partial-close")
    assert persisted["state"]["position"]["quantity"] == pytest.approx(0.06)
    assert persisted["state"]["position"]["realized_quantity"] == pytest.approx(0.04)
    assert store.get_order(order.order_id).filled_quantity == pytest.approx(0.04)
    assert len(persisted["state"]["history"]) == 0

def test_partial_close_database_failure_keeps_position_and_balance_unchanged(tmp_path, monkeypatch):
    store = PaperOrderStateStore(tmp_path / "partial-close-failure.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-close-failure",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    order = store.register_order_with_intent(
        "close-fail", "BTCUSDT", "SELL", 0.1,
        account_key="partial-close-failure",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="close-fail-submit", status="SUBMITTED",
        expected_version=order.version,
    )
    position = Position(**{**asdict(trader.position), "close_order_id": order.order_id})
    trader._persist_state(position=position)
    trader.position = position
    before = (trader.balance, trader.position.quantity, trader.position.entry_fee)
    monkeypatch.setattr(store, "commit_account_partial_fill", lambda *a, **k: (_ for _ in ()).throw(OSError("db down")))
    with pytest.raises(RuntimeError):
        trader.apply_partial_close_fill(
            order.order_id, 0.05, 110,
            expected_order_version=submitted.version,
            event_id="close-fail-fill",
        )
    assert (trader.balance, trader.position.quantity, trader.position.entry_fee) == before
    assert store.get_order(order.order_id).status == "SUBMITTED"


def test_partial_close_rejects_wrong_order_direction_and_overlapping_position(tmp_path):
    store = PaperOrderStateStore(tmp_path / "partial-close-invalid.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0, slippage_rate=0,
        state_store=store, account_key="partial-close-invalid",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 90)
    order = store.register_order_with_intent(
        "wrong-close", "BTCUSDT", "BUY", 0.1,
        account_key="partial-close-invalid",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "short",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="wrong-close-submit", status="SUBMITTED",
        expected_version=order.version,
    )
    position = Position(**{**asdict(trader.position), "close_order_id": order.order_id})
    trader._persist_state(position=position)
    trader.position = position
    with pytest.raises(ValueError, match="方向"):
        trader.apply_partial_close_fill(
            order.order_id, 0.05, 110,
            expected_order_version=submitted.version,
            event_id="wrong-close-fill",
        )
    assert trader.position.quantity == 0.1



def test_paper_trader_rejects_symlink_state_file(tmp_path):
    real_state = tmp_path / "real-state.json"
    PaperTrader(state_file=real_state)
    linked_state = tmp_path / "linked-state.json"
    linked_state.symlink_to(real_state)
    with pytest.raises(ValueError, match="符号链接"):
        PaperTrader(state_file=linked_state)


def test_paper_trader_rejects_symlink_state_parent(tmp_path):
    real_directory = tmp_path / "real-state-dir"
    real_directory.mkdir()
    linked_directory = tmp_path / "linked-state-dir"
    linked_directory.symlink_to(real_directory, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接目录"):
        PaperTrader(state_file=linked_directory / "paper.json")


def test_paper_trader_rechecks_state_path_before_persisting(tmp_path):
    state_file = tmp_path / "paper.json"
    trader = PaperTrader(state_file=state_file)
    target = tmp_path / "outside.json"
    target.write_text('{"do_not_modify": true}', encoding="utf-8")
    state_file.unlink()
    state_file.symlink_to(target)
    with pytest.raises(ValueError, match="符号链接"):
        trader._persist_state()
    assert target.read_text(encoding="utf-8") == '{"do_not_modify": true}'


def test_paper_trader_rechecks_parent_path_before_persisting(tmp_path):
    real_directory = tmp_path / "real"
    real_directory.mkdir()
    state_file = real_directory / "paper.json"
    trader = PaperTrader(state_file=state_file)
    moved_directory = tmp_path / "moved"
    real_directory.rename(moved_directory)
    linked_directory = tmp_path / "real"
    linked_directory.symlink_to(moved_directory, target_is_directory=True)
    with pytest.raises(ValueError, match="符号链接目录"):
        trader._persist_state()


def test_paper_trader_daily_risk_uses_liquidation_equity_not_only_closed_trades():
    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )

    opened = trader.account_risk_manager.snapshot()
    assert opened["equity_tracking_enabled"] is True
    assert opened["daily_net_pnl"] < 0
    assert opened["daily_net_pnl"] == pytest.approx(
        trader.balance
        + (99.95 - 100.05) * 0.1
        - 99.95 * 0.1 * trader.fee_rate
        - 200
    )

    trader.update_price("BTCUSDT", 90)
    closed = trader.account_risk_manager.snapshot()
    assert trader.position is None
    assert closed["daily_net_pnl"] == pytest.approx(trader.balance - 200)


def test_unrealized_daily_risk_halt_is_persisted_before_process_restart(tmp_path):
    store = PaperOrderStateStore(str(tmp_path / "daily-risk.sqlite3"))
    trader = PaperTrader(
        initial_balance=200,
        max_daily_loss_percent=0.001,
        fee_rate=0.001,
        slippage_rate=0.0005,
        state_store=store,
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.08,
        entry_price=100,
        stop_loss=90,
    )

    # This loss exceeds the 2% daily equity limit but does not hit the stop.
    trader.update_price("BTCUSDT", 97)
    saved = store.load_account_snapshot("paper-main")
    assert saved is not None
    risk = saved["state"]["account_risk"]
    assert risk["daily_halted"] is True
    assert risk["daily_net_pnl"] <= -0.2
    assert risk["equity_tracking_enabled"] is True

    restored = PaperTrader(
        initial_balance=200,
        max_daily_loss_percent=0.001,
        fee_rate=0.001,
        slippage_rate=0.0005,
        state_store=store,
    )
    assert restored.position is not None
    assert restored.account_risk_manager.daily_halted is True
    assert restored.account_risk_manager.can_open(
        restored.balance,
    )["allowed"] is False


def test_trend_pyramid_requires_profit_confirmation_small_size_and_tighter_stop():
    trader = PaperTrader(initial_balance=200)
    original = trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    updated = trader.add_trend_position(
        quantity=0.02, market_price=110, new_stop_loss=102,
        trend_confirmed=True, structure_confirmed=True,
    )
    assert updated.quantity == pytest.approx(0.12)
    assert updated.stop_loss == 102
    assert updated.entry_price > original.entry_price
    assert trader.balance < 200


def test_trend_pyramid_rejects_loss_averaging_and_unconfirmed_trend():
    trader = PaperTrader(initial_balance=200)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    with pytest.raises(ValueError, match="未盈利"):
        trader.add_trend_position(
            quantity=0.01, market_price=98, new_stop_loss=96,
            trend_confirmed=True, structure_confirmed=True,
        )
    with pytest.raises(ValueError, match="未重新确认"):
        trader.add_trend_position(
            quantity=0.01, market_price=110, new_stop_loss=102,
            trend_confirmed=False, structure_confirmed=True,
        )
    assert trader.position.quantity == pytest.approx(0.1)


def test_trend_pyramid_rejects_oversized_add_and_stop_widening():
    trader = PaperTrader(initial_balance=200)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    with pytest.raises(ValueError, match="25%"):
        trader.add_trend_position(
            quantity=0.03, market_price=110, new_stop_loss=102,
            trend_confirmed=True, structure_confirmed=True,
        )
    with pytest.raises(ValueError, match="必须收紧"):
        trader.add_trend_position(
            quantity=0.01, market_price=110, new_stop_loss=94,
            trend_confirmed=True, structure_confirmed=True,
        )
    assert trader.position.quantity == pytest.approx(0.1)


def test_trend_pyramid_rejects_addition_that_increases_stop_risk():
    trader = PaperTrader(initial_balance=200)
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    with pytest.raises(ValueError, match="扩大原持仓止损风险"):
        trader.add_trend_position(
            quantity=0.02, market_price=110, new_stop_loss=96,
            trend_confirmed=True, structure_confirmed=True,
        )
    assert trader.position.quantity == pytest.approx(0.1)



def test_trend_pyramid_fails_closed_when_order_event_store_is_configured(tmp_path):
    store = PaperOrderStateStore(tmp_path / "paper.sqlite3")
    trader = PaperTrader(
        initial_balance=200,
        state_store=store,
        account_key="paper-main",
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    with pytest.raises(ValueError, match="ADD订单事件与统一账户结算尚未接入"):
        trader.add_trend_position(
            quantity=0.01, market_price=110, new_stop_loss=102,
            trend_confirmed=True, structure_confirmed=True,
        )
    assert trader.position.quantity == pytest.approx(0.1)


def test_new_trade_cannot_increase_risk_after_a_loss():
    trader = PaperTrader(initial_balance=200)
    trader.account_risk_manager.can_open(trader.balance)
    trader.account_risk_manager.consecutive_losses = 1
    trader.account_risk_manager.last_approved_trade_risk = 0.2
    with pytest.raises(ValueError, match="连续亏损后的仓位风险限制"):
        trader.open_position(
            symbol="BTCUSDT", side="long", quantity=0.1,
            entry_price=100, stop_loss=95,
        )
    assert trader.position is None
    assert trader.account_risk_manager.last_approved_trade_risk == pytest.approx(0.2)


def test_new_trade_after_loss_may_keep_or_reduce_prior_risk():
    trader = PaperTrader(initial_balance=200)
    trader.account_risk_manager.can_open(trader.balance)
    trader.account_risk_manager.consecutive_losses = 1
    trader.account_risk_manager.last_approved_trade_risk = 1.0
    position = trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    assert position.symbol == "BTCUSDT"
    assert trader.account_risk_manager.last_approved_trade_risk < 1.0


def test_legacy_loss_state_without_prior_risk_fails_closed():
    trader = PaperTrader(initial_balance=200)
    trader.account_risk_manager.can_open(trader.balance)
    trader.account_risk_manager.consecutive_losses = 1
    trader.account_risk_manager.last_approved_trade_risk = None
    with pytest.raises(ValueError, match="missing_post_loss_risk_evidence"):
        trader.open_position(
            symbol="BTCUSDT", side="long", quantity=0.1,
            entry_price=100, stop_loss=95,
        )
    assert trader.position is None


def test_prior_trade_risk_survives_restart_and_blocks_risk_escalation(tmp_path):
    store = PaperOrderStateStore(tmp_path / "prior-risk.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.0005,
        state_store=store, account_key="prior-risk",
    )
    trader.open_position(
        symbol="BTCUSDT", side="long", quantity=0.1,
        entry_price=100, stop_loss=95,
    )
    first_risk = trader.account_risk_manager.last_approved_trade_risk
    assert first_risk is not None
    trader.close_position(exit_price=94, reason="manual")

    restored = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.0005,
        state_store=PaperOrderStateStore(store.database_path),
        account_key="prior-risk",
    )
    assert restored.account_risk_manager.consecutive_losses == 1
    assert restored.account_risk_manager.last_approved_trade_risk == pytest.approx(first_risk)
    with pytest.raises(ValueError, match="连续亏损后的仓位风险限制"):
        restored.open_position(
            symbol="BTCUSDT", side="long", quantity=0.1,
            entry_price=100, stop_loss=94,
        )
    assert restored.position is None



def test_closed_trade_history_preserves_position_and_order_references():
    trader = PaperTrader(initial_balance=200, fee_rate=0, slippage_rate=0)
    trader.open_position(
        "BTCUSDT", "long", 0.1, 100, stop_loss=95,
    )
    position_id = trader.position.position_id
    entry_order_id = trader.position.entry_order_id
    trader.close_position(110, reason="manual")
    trade = trader.history[-1]
    assert trade["position_id"] == position_id
    assert trade["entry_order_id"] == entry_order_id
    assert trade["close_order_id"] is None


class _PyramidValidationStateStore:
    """Minimal paper state-store contract for fail-closed validation tests."""

    def load_account_snapshot(self, account_key):
        return None

    def save_account_snapshot(self, account_key, state, expected_version=0, **kwargs):
        return 1

    def mark_funding_ledger_reconciliation_required(self, account_key):
        return {
            "account_key": account_key,
            "ledger_version": 0,
            "status": "reconciliation_required",
        }

    def verify_funding_history_anchors(self, account_key, account_state):
        return {
            "account_key": account_key,
            "status": "reconciliation_required",
            "reason": "test_state_store_has_no_database",
            "ledger_version": 0,
            "cumulative_cashflow": "0",
        }

    def commit_account_fill(self, *args, **kwargs):
        raise AssertionError("validation must reject before any fill commit")

    def commit_account_partial_fill(self, *args, **kwargs):
        raise AssertionError("validation must reject before any partial-fill commit")

    def get_order_for_account(self, account_key, order_id):
        raise AssertionError("validation must reject before order lookup")


def _pyramid_validation_trader():
    trader = PaperTrader(
        initial_balance=200,
        state_store=_PyramidValidationStateStore(),
    )
    trader.open_position(
        symbol="BTCUSDT",
        side="long",
        quantity=0.1,
        entry_price=100,
        stop_loss=95,
    )
    return trader


def test_pyramid_partial_fill_requires_shared_sqlite_store():
    trader = PaperTrader(initial_balance=200)
    with pytest.raises(RuntimeError, match="shared SQLite"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


def test_pyramid_partial_fill_requires_existing_position():
    trader = PaperTrader(
        initial_balance=200,
        state_store=_PyramidValidationStateStore(),
    )
    with pytest.raises(ValueError, match="existing open paper position"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


@pytest.mark.parametrize("order_id", [None, "", "   ", 1])
def test_pyramid_partial_fill_rejects_invalid_order_id(order_id):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="order_id invalid"):
        trader.apply_partial_pyramid_add_fill(
            order_id, 0.01, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


@pytest.mark.parametrize("event_id", [None, "", "   ", 1])
def test_pyramid_partial_fill_rejects_invalid_event_id(event_id):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="event_id invalid"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=0,
            event_id=event_id,
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


@pytest.mark.parametrize("quantity", [0, -1, float("nan"), float("inf"), True, "0.1"])
def test_pyramid_partial_fill_rejects_invalid_quantity(quantity):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="fill_quantity"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", quantity, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


@pytest.mark.parametrize("price", [0, -1, float("nan"), float("inf"), True, "110"])
def test_pyramid_partial_fill_rejects_invalid_price(price):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="fill_price"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, price,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


@pytest.mark.parametrize("version", [True, -1, 0.5, "0"])
def test_pyramid_partial_fill_rejects_invalid_order_version(version):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="expected_order_version"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=version,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
        )


def test_pyramid_partial_fill_requires_mapping_payload():
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="must be a mapping"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill=None,
        )


@pytest.mark.parametrize("event_time", [-1, float("nan"), float("inf"), True, "1"])
def test_pyramid_partial_fill_rejects_invalid_event_time(event_time):
    trader = _pyramid_validation_trader()
    with pytest.raises(ValueError, match="event_time invalid"):
        trader.apply_partial_pyramid_add_fill(
            "order-1", 0.01, 110,
            expected_order_version=0,
            event_id="event-1",
            unified_pyramid_ledger=object(),
            unified_pyramid_fill={},
            event_time=event_time,
        )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_account_state_json_validation_rejects_non_finite_nested_values(value):
    with pytest.raises(ValueError, match="non-finite|非有限"):
        _validate_json_values({"positions": [{"quantity": value}]})


def test_account_state_json_validation_accepts_nested_json_values():
    _validate_json_values({
        "enabled": True,
        "empty": None,
        "version": 2,
        "symbol": "BTCUSDT",
        "nested": [1.25, {"side": "long"}],
    })


def test_account_state_json_validation_rejects_non_string_mapping_keys():
    with pytest.raises(ValueError, match="字典键必须是字符串"):
        _validate_json_values({1: "invalid"})


def test_account_state_json_validation_rejects_unsupported_objects():
    with pytest.raises(ValueError, match="不支持的数据类型"):
        _validate_json_values({"unsupported": object()})


def test_account_state_json_parser_rejects_non_standard_constants():
    with pytest.raises(ValueError, match="非法数值"):
        _reject_json_constant("NaN")


@pytest.mark.parametrize("value", [True, "1", None, float("nan"), float("inf"), pytest.param(10**10000, id="extremely_large_integer")])
def test_account_numeric_validator_rejects_invalid_values(value):
    assert _valid_number(value) is False


@pytest.mark.parametrize(
    "kwargs",
    [
        {"initial_balance": 0},
        {"initial_balance": float("nan")},
        {"fee_rate": -0.1},
        {"fee_rate": 0.02},
        {"slippage_rate": -0.1},
        {"slippage_rate": 0.03},
        {"allow_short": 1},
        {"account_lease_owner_id": ""},
        {"account_lease_owner_id": 123},
        {"cooldown_seconds": -1},
        {"cooldown_seconds": 86401},
        {"cooldown_seconds": float("nan")},
    ],
)
def test_paper_trader_rejects_unsafe_account_configuration(kwargs):
    with pytest.raises(ValueError):
        PaperTrader(**kwargs)

def test_full_close_fill_replay_after_restart_does_not_duplicate_trade(tmp_path):
    store = PaperOrderStateStore(tmp_path / "full-close-replay.sqlite3")
    trader = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=store, account_key="full-close-replay",
    )
    trader.open_position("BTCUSDT", "long", 0.1, 100, 99.5)
    order = store.register_order_with_intent(
        "full-close-replay", "BTCUSDT", "SELL", 0.1,
        account_key="full-close-replay",
        intent={
            "intent_type": "CLOSE", "symbol": "BTCUSDT", "side": "long",
            "quantity": 0.1, "reason": "manual",
            "position_identity": trader.position.position_id,
        },
    )
    submitted = store.apply_event(
        order.order_id, event_id="full-close-replay-submit",
        status="SUBMITTED", expected_version=order.version,
    )
    position = Position(
        **{**asdict(trader.position), "close_order_id": order.order_id}
    )
    trader._persist_state(position=position)
    trader.position = position

    fill_event_time = max(time.time(), submitted.updated_at + 0.001)
    first = trader.apply_partial_close_fill(
        order.order_id, 0.1, 110,
        expected_order_version=submitted.version,
        event_id="full-close-replay-fill", event_time=fill_event_time,
    )
    assert first["status"] == "closed"
    assert trader.position is None
    assert len(trader.history) == 1
    balance_after_fill = trader.balance
    history_after_fill = list(trader.history)
    filled_after_fill = store.get_order(order.order_id).filled_quantity

    recovered = PaperTrader(
        initial_balance=200, fee_rate=0.001, slippage_rate=0.001,
        state_store=PaperOrderStateStore(store.database_path),
        account_key="full-close-replay",
    )
    assert recovered.position is None
    assert recovered.history == history_after_fill
    risk_before_replay = recovered.account_risk_manager.snapshot()

    replay = recovered.apply_partial_close_fill(
        order.order_id, 0.1, 110,
        expected_order_version=submitted.version,
        event_id="full-close-replay-fill", event_time=fill_event_time,
    )

    assert replay["status"] == "duplicate"
    assert recovered.position is None
    assert recovered.balance == pytest.approx(balance_after_fill)
    assert recovered.history == history_after_fill
    assert len(recovered.history) == 1
    assert store.get_order(order.order_id).filled_quantity == pytest.approx(
        filled_after_fill
    )
    assert recovered.account_risk_manager.snapshot() == risk_before_replay
