import pytest

from backend.trading.paper_trader import PaperTrader
from backend.trading.trade_review import review_trade, review_trades


def make_trade(
    side="long",
    is_altcoin=False,
    exit_price=110,
    reason=None,
):
    if reason is None:
        if side == "long" and exit_price >= 110:
            reason = "take_profit"
        elif side == "long" and exit_price <= 95:
            reason = "stop_loss"
        elif side == "short" and exit_price <= 90:
            reason = "take_profit"
        elif side == "short" and exit_price >= 105:
            reason = "stop_loss"
        else:
            reason = "manual"

    trader = PaperTrader(
        initial_balance=200,
        allow_short=True,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    trader.open_position(
        symbol="DOGEUSDT" if is_altcoin else "BTCUSDT",
        side=side,
        quantity=0.05 if is_altcoin else 0.1,
        entry_price=100,
        stop_loss=95 if side == "long" else 105,
        take_profit=110 if side == "long" else 90,
        is_altcoin=is_altcoin,
        short_approved=(side == "short"),
    )
    return trader.close_position(
        exit_price=exit_price,
        reason=reason,
    )


def test_review_trade_reports_long_net_profit_and_r_multiple():
    trade = make_trade("long")

    result = review_trade(trade)

    assert result["symbol"] == "BTCUSDT"
    assert result["side"] == "long"
    assert result["outcome"] == "win"
    assert result["net_pnl"] == trade["net_pnl"]
    assert result["planned_risk"] > 0
    assert result["r_multiple"] > 0
    assert result["causal_conclusion"] is None
    assert result["strategy_change_recommended"] is False


def test_review_trade_supports_short_and_altcoin_labels():
    trade = make_trade(
        side="short",
        is_altcoin=True,
        exit_price=90,
    )

    result = review_trade(trade)

    assert result["side"] == "short"
    assert result["is_altcoin"] is True
    assert result["outcome"] == "win"
    assert "山寨币交易，需单独评估风险和样本表现" in result["notes"]


def test_review_trade_detects_fee_drag_that_erases_gross_profit():
    trade = make_trade(
        "long",
        exit_price=100.2,
        reason="manual",
    )

    result = review_trade(trade)

    assert trade["gross_pnl"] > 0
    assert trade["net_pnl"] < 0
    assert "毛盈利被交易费用完全抵消" in result["notes"]


def test_review_trade_rejects_inconsistent_fee_accounting():
    trade = make_trade("long")
    trade["fees"] += 1

    with pytest.raises(ValueError, match="费用或净盈亏"):
        review_trade(trade)


def test_review_trade_rejects_inconsistent_slippage():
    trade = make_trade("long")
    trade["entry_slippage"] += 1

    with pytest.raises(ValueError, match="滑点"):
        review_trade(trade)


@pytest.mark.parametrize(
    "field,value",
    [
        ("quantity", True),
        ("entry_price", float("nan")),
        ("net_pnl", float("inf")),
        ("fees", -1),
    ],
)
def test_review_trade_rejects_invalid_numeric_fields(field, value):
    trade = make_trade("long")
    trade[field] = value

    with pytest.raises(ValueError):
        review_trade(trade)


def test_review_trades_aggregates_by_side_and_asset_type():
    trades = [
        make_trade("long", is_altcoin=False, exit_price=110),
        make_trade("short", is_altcoin=True, exit_price=90),
        make_trade("long", is_altcoin=True, exit_price=90),
    ]

    result = review_trades(trades)

    assert result["total_trades"] == 3
    assert result["summary"]["wins"] == 2
    assert result["summary"]["losses"] == 1
    assert result["by_side"]["long"]["trades"] == 2
    assert result["by_side"]["short"]["trades"] == 1
    assert result["by_asset_type"]["altcoin"]["trades"] == 2
    assert result["by_asset_type"]["non_altcoin"]["trades"] == 1


def test_review_trades_empty_history():
    result = review_trades([])

    assert result["total_trades"] == 0
    assert result["reviews"] == []
    assert result["summary"]["net_pnl"] == 0


def test_review_trades_rejects_non_list_input():
    with pytest.raises(ValueError, match="列表"):
        review_trades({})



def test_review_trade_rejects_exit_reason_that_does_not_match_price():
    trade = make_trade("long", exit_price=110)
    trade["reason"] = "stop_loss"

    with pytest.raises(ValueError, match="止损平仓价格"):
        review_trade(trade)
