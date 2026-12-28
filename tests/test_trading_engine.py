import math
import time

import pytest

import backend.trading.trading_engine as trading_engine_module
from backend.trading.paper_trader import PaperTrader
from backend.trading.trading_engine import TradingEngine
from backend.risk.market_event_filter import MarketEventRiskFilter


def make_klines(close_time=None):
    if close_time is None:
        close_time = int(time.time() * 1000) - 1000

    return [{
        "open_time": close_time - 299999,
        "close_time": close_time,
        "open": 100,
        "high": 101,
        "low": 99,
        "close": 100,
        "volume": 1000,
    }]




def make_order_book(symbol="BTCUSDT", mid=100):
    return {
        "symbol": symbol,
        "status": "success",
        "timestamp": int(time.time() * 1000),
        "last_update_id": 1,
        "bids": [
            [str(mid - 0.01), "1000"],
            [str(mid - 0.10), "1000"],
        ],
        "asks": [
            [str(mid + 0.01), "1000"],
            [str(mid + 0.10), "1000"],
        ],
    }

def patch_analysis(monkeypatch, decision="LONG", atr_ratio=0.01):
    class ValidChecker:
        def __init__(self, interval):
            self.interval = interval

        def check(self, klines, current_time=None):
            return {"valid": True, "errors": []}

    monkeypatch.setattr(
        trading_engine_module,
        "KlineIntegrityChecker",
        ValidChecker,
    )
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_trend",
        lambda *args, **kwargs: {
            "direction": "bearish" if decision == "SHORT" else "bullish",
        },
    )
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_atr",
        lambda *args, **kwargs: {
            "status": "success",
            "atr": 1,
            "atr_ratio": atr_ratio,
        },
    )
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_market_structure",
        lambda *args, **kwargs: {
            "direction": "bearish" if decision == "SHORT" else "bullish",
            "swing_highs": [],
            "swing_lows": [],
        },
    )
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_liquidity",
        lambda *args, **kwargs: {
            "status": "success",
            "latest_close": 100,
            "buy_side_liquidity": [105, 110],
            "sell_side_liquidity": [95, 90],
            "nearest_buy_side": 105,
            "nearest_sell_side": 95,
        },
    )
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_volume",
        lambda *args, **kwargs: {"status": "normal"},
    )
    monkeypatch.setattr(
        trading_engine_module,
        "make_decision",
        lambda *args, **kwargs: {
            "decision": decision,
            "reasons": ["测试信号"],
            "liquidity_target": 115 if decision == "LONG" else 90,
        },
    )


def test_analyze_generates_long_with_dynamic_stop(monkeypatch):
    patch_analysis(monkeypatch)
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)

    result = engine.analyze(
        "BTCUSDT",
        make_klines(),
    )

    assert result["status"] == "success"
    assert result["decision"] == "LONG"
    assert result["stop_loss"] == pytest.approx(93.5)
    assert result["take_profit"] == 115
    assert result["risk_reward_ratio"] > 0
    assert result["short_approved"] is False
    assert trader.position is None


def test_analyze_short_runs_separate_short_guard(monkeypatch):
    patch_analysis(monkeypatch, decision="SHORT")
    trader = PaperTrader(allow_short=True, fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)

    result = engine.analyze(
        "BTCUSDT",
        make_klines(),
    )

    assert result["status"] == "success"
    assert result["decision"] == "SHORT"
    assert result["stop_loss"] == pytest.approx(106.5)
    assert result["take_profit"] == 90
    assert result["risk_reward_ratio"] > 0
    assert result["short_approved"] is True
    assert trader.position is None


def test_altcoin_short_is_rejected_above_three_percent_atr(monkeypatch):
    patch_analysis(
        monkeypatch,
        decision="SHORT",
        atr_ratio=0.04,
    )
    engine = TradingEngine()

    result = engine.analyze(
        "DOGEUSDT",
        make_klines(),
        is_altcoin=True,
    )

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"
    assert "做空专项审核未通过" in result["reasons"][0]


def test_analyze_rejects_stale_latest_kline(monkeypatch):
    patch_analysis(monkeypatch)
    engine = TradingEngine(max_market_data_delay=30)
    now_ms = int(time.time() * 1000)
    stale_open_time = (
        (now_ms - 900_000) // 300_000
    ) * 300_000
    stale_close_time = stale_open_time + 299_999

    result = engine.analyze(
        "BTCUSDT",
        make_klines(stale_close_time),
        interval="5m",
    )

    assert result["status"] == "hold"
    assert "已过期" in result["reasons"][0]


def test_execute_opens_only_simulated_position():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 93.5,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100.05,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "executed"
    assert result["risk_reward_ratio"] > 0
    assert trader.position is not None
    assert result["take_profit"] == trader.position.take_profit
    assert trader.position.symbol == "BTCUSDT"
    assert trader.position.side == "long"


def test_execute_enforces_altcoin_position_and_risk_limits():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "DOGEUSDT",
        "decision": "LONG",
        "is_altcoin": True,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 90,
        "take_profit": 122,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="DOGEUSDT",
        order_book=make_order_book("DOGEUSDT"),
    )

    assert result["status"] == "executed"
    assert result["position_value"] <= 10
    assert result["risk_amount"] <= 0.5


def test_execute_rejects_stale_quote():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time() - 60,
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "过期" in result["reason"]


def test_execute_rejects_entry_price_far_from_analysis():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=101,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "偏离" in result["reason"]


def test_execute_rejects_short_without_short_approval():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "SHORT",
        "is_altcoin": False,
        "short_approved": False,
        "short_audit": {"approved": False, "reason": "拒绝"},
        "current_price": 100,
        "atr": 1,
        "stop_loss": 105,
        "take_profit": 90,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "专项审核" in result["reason"]


def test_execute_rejects_invalid_market_timestamp():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=True,
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"


def test_invalid_engine_configuration_is_rejected():
    with pytest.raises(ValueError):
        TradingEngine(trend_short_period=50, trend_long_period=20)

    with pytest.raises(ValueError):
        TradingEngine(max_entry_deviation_atr=0)


def test_execute_short_requires_and_accepts_short_audit_evidence():
    trader = PaperTrader(allow_short=True, fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "SHORT",
        "is_altcoin": False,
        "short_approved": True,
        "short_audit": {
            "approved": True,
            "reason": ["通过专项审核"],
        },
        "trend_direction": "bearish",
        "structure_direction": "bearish",
        "volume_status": "normal",
        "atr_ratio": 0.02,
        "has_nearby_support": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 106.5,
        "take_profit": 90,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "executed"
    assert trader.position.side == "short"



def test_execute_rejects_short_when_paper_account_short_is_disabled():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "SHORT",
        "is_altcoin": False,
        "short_approved": True,
        "short_audit": {
            "approved": True,
            "reason": ["通过专项审核"],
        },
        "trend_direction": "bearish",
        "structure_direction": "bearish",
        "volume_status": "normal",
        "atr_ratio": 0.02,
        "has_nearby_support": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 106.5,
        "take_profit": 90,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "默认关闭做空" in result["reason"]
    assert trader.position is None

def test_execute_rejects_quote_for_different_symbol():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="ETHUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "交易对不一致" in result["reason"]


def test_update_price_rejects_stale_tick_without_closing_position():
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
    )
    engine = TradingEngine(paper_trader=trader)

    result = engine.update_price(
        "BTCUSDT",
        90,
        timestamp=time.time() - 60,
    )

    assert result["status"] == "rejected"
    assert trader.position is not None
    assert trader.history == []


def test_update_price_closes_position_on_fresh_stop_price():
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
    )
    engine = TradingEngine(paper_trader=trader)

    result = engine.update_price(
        "BTCUSDT",
        94,
        timestamp=time.time(),
    )

    assert result["status"] == "closed"
    assert result["trade"]["reason"] == "stop_loss"
    assert trader.position is None


def test_full_real_analysis_to_paper_execution_pipeline():
    interval_ms = 300_000
    now_ms = int(time.time() * 1000)
    first_open_time = (
        now_ms // interval_ms - 100
    ) * interval_ms

    klines = []

    for index in range(100):
        close = (
            100
            + index * 0.1
            + 2 * math.sin(index * math.pi / 5)
        )
        open_time = first_open_time + index * interval_ms

        klines.append({
            "open_time": open_time,
            "close_time": open_time + interval_ms - 1,
            "open": close,
            "high": close + 0.5,
            "low": close - 0.5,
            "close": close,
            "volume": 1000,
        })

    trader = PaperTrader(
        initial_balance=200,
        fee_rate=0.001,
        slippage_rate=0.0005,
    )
    engine = TradingEngine(
        paper_trader=trader,
        min_risk_reward_ratio=0.1,
        min_altcoin_risk_reward_ratio=0.1,
    )

    analysis = engine.analyze(
        "BTCUSDT",
        klines,
        interval="5m",
    )

    assert analysis["status"] == "success"
    assert analysis["decision"] == "LONG"
    assert analysis["stop_loss"] < analysis["current_price"]

    execution = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=analysis["current_price"],
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(
            "BTCUSDT",
            mid=analysis["current_price"],
        ),
    )

    assert execution["status"] == "executed", execution
    assert trader.position is not None
    assert trader.position.side == "long"
    assert execution["risk_amount"] <= 1.0
    assert execution["position_value"] <= 40.0


def test_execute_rejects_missing_order_book():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=None,
    )

    assert result["status"] == "rejected"
    assert "订单簿" in result["reason"]


def test_execute_rejects_stale_order_book():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    book = make_order_book()
    book["timestamp"] = int((time.time() - 60) * 1000)

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=book,
    )

    assert result["status"] == "rejected"
    assert "订单簿" in result["reason"]


def test_execute_rejects_order_book_with_excessive_spread():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    book = make_order_book()
    book["bids"] = [["99", "1000"]]
    book["asks"] = [["101", "1000"]]

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=book,
    )

    assert result["status"] == "rejected"
    assert "订单簿风险审核" in result["reason"]


def test_execute_uses_order_book_estimated_fill_as_entry_reference():
    trader = PaperTrader(
        fee_rate=0,
        slippage_rate=0,
    )
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    book = make_order_book()
    book["asks"] = [
        ["100.01", "0.1"],
        ["100.10", "1000"],
    ]

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=book,
    )

    assert result["status"] == "executed"
    assert result["entry_price"] == pytest.approx(100.055, abs=0.001)


def test_execute_rejects_quote_far_from_order_book_mid():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 10,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100.6,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "订单簿中间价" in result["reason"]


def test_analyze_rejects_take_profit_on_wrong_side(monkeypatch):
    patch_analysis(monkeypatch)
    original_decision = trading_engine_module.make_decision

    def invalid_target(*args, **kwargs):
        result = original_decision(*args, **kwargs)
        result["liquidity_target"] = 99
        return result

    monkeypatch.setattr(
        trading_engine_module,
        "make_decision",
        invalid_target,
    )
    engine = TradingEngine()

    result = engine.analyze(
        "BTCUSDT",
        make_klines(),
    )

    assert result["status"] == "hold"
    assert "止盈目标" in result["reasons"][0]


def test_analyze_rejects_signal_below_minimum_risk_reward(monkeypatch):
    patch_analysis(monkeypatch)
    original_decision = trading_engine_module.make_decision

    def low_reward(*args, **kwargs):
        result = original_decision(*args, **kwargs)
        result["liquidity_target"] = 102
        return result

    monkeypatch.setattr(
        trading_engine_module,
        "make_decision",
        low_reward,
    )
    engine = TradingEngine()

    result = engine.analyze(
        "BTCUSDT",
        make_klines(),
    )

    assert result["status"] == "hold"
    assert "风险收益比" in result["reasons"][0]


def test_altcoin_requires_higher_minimum_risk_reward(monkeypatch):
    patch_analysis(monkeypatch)
    original_decision = trading_engine_module.make_decision

    def medium_reward(*args, **kwargs):
        result = original_decision(*args, **kwargs)
        result["liquidity_target"] = 110
        return result

    monkeypatch.setattr(
        trading_engine_module,
        "make_decision",
        medium_reward,
    )
    engine = TradingEngine()

    normal_result = engine.analyze(
        "BTCUSDT",
        make_klines(),
    )
    altcoin_result = engine.analyze(
        "DOGEUSDT",
        make_klines(),
        is_altcoin=True,
    )

    assert normal_result["status"] == "success"
    assert altcoin_result["status"] == "hold"
    assert "风险收益比" in altcoin_result["reasons"][0]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_risk_reward_ratio": 0},
        {"min_altcoin_risk_reward_ratio": 1},
        {"min_risk_reward_ratio": 2, "min_altcoin_risk_reward_ratio": 1},
        {"min_risk_reward_ratio": float("nan")},
    ],
)
def test_trading_engine_rejects_invalid_risk_reward_thresholds(kwargs):
    with pytest.raises(ValueError, match="风险收益比"):
        TradingEngine(**kwargs)


def test_execute_rechecks_risk_reward_after_order_book_fill():
    trader = PaperTrader(
        fee_rate=0,
        slippage_rate=0,
    )
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 107.5,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "实际风险收益比" in result["reason"]
    assert trader.position is None



def test_execute_rechecks_reward_ratio_after_simulated_entry_slippage():
    trader = PaperTrader(
        fee_rate=0,
        slippage_rate=0.01,
    )
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 108,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    # 参考价RR约1.6，但开仓滑点后实际RR明显低于1.5。
    assert result["status"] == "rejected"
    assert "实际风险收益比" in result["reason"]
    assert trader.position is None



def test_execute_rejects_order_book_too_old_relative_to_quote():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    quote_timestamp = time.time()
    book = make_order_book()
    book["timestamp"] = int((quote_timestamp - 5) * 1000)

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=quote_timestamp,
        entry_symbol="BTCUSDT",
        order_book=book,
    )

    assert result["status"] == "rejected"
    assert "相对最新报价过旧" in result["reason"]



def test_execute_rejects_forged_short_approval_without_bearish_evidence():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "SHORT",
        "is_altcoin": False,
        "short_approved": True,
        "short_audit": {
            "approved": True,
            "reason": ["伪造通过"],
        },
        "trend_direction": "bullish",
        "structure_direction": "bullish",
        "volume_status": "normal",
        "atr_ratio": 0.02,
        "has_nearby_support": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 106.5,
        "take_profit": 90,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "执行阶段" in result["reason"]
    assert result["short_audit"]["approved"] is False



def test_execute_rechecks_nearby_support_from_price_structure():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "SHORT",
        "is_altcoin": False,
        "short_approved": True,
        "short_audit": {
            "approved": True,
            "reason": ["伪造通过"],
        },
        "trend_direction": "bearish",
        "structure_direction": "bearish",
        "volume_status": "normal",
        "atr_ratio": 0.01,
        "has_nearby_support": False,
        "nearest_support": 99,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 106.5,
        "take_profit": 90,
    }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert result["short_audit"]["approved"] is False
    assert any(
        "支撑" in reason
        for reason in result["short_audit"]["reason"]
    )



def test_execute_rejects_analysis_without_engine_signature():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }

    result = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "未由当前交易引擎签发" in result["reason"]


def test_execute_rejects_analysis_modified_after_signing():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    engine._seal_analysis(analysis)
    analysis["stop_loss"] = 99

    result = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "内容已被修改" in result["reason"]


def test_execute_rejects_analysis_signed_by_another_engine():
    first_engine = TradingEngine()
    second_engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    first_engine._seal_analysis(analysis)

    result = second_engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"



def test_execute_rejects_stale_signed_analysis():
    engine = TradingEngine()
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
        "analysis_timestamp": time.time() - 60,
    }
    engine._seal_analysis(analysis)

    result = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert result["status"] == "rejected"
    assert "分析结果已过期" in result["reason"]



def test_execute_rejects_replay_of_previously_used_analysis():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    engine._seal_analysis(analysis)

    first = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )
    assert first["status"] == "executed"

    trader.close_position(exit_price=105)

    replay = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
    )

    assert replay["status"] == "rejected"
    assert "已经尝试执行过" in replay["reason"]



def test_analyze_rejects_future_injected_current_time():
    engine = TradingEngine()
    future_time = int(time.time() * 1000) + 60_000

    result = engine.analyze(
        "BTCUSDT",
        [],
        current_time=future_time,
    )

    assert result["status"] == "hold"
    assert "不能位于当前真实时间之后" in result["reasons"][0]


@pytest.mark.parametrize("current_time", [True, -1, 1.5, "123"])
def test_analyze_rejects_invalid_injected_current_time(current_time):
    engine = TradingEngine()

    result = engine.analyze(
        "BTCUSDT",
        [],
        current_time=current_time,
    )

    assert result["status"] == "hold"
    assert "非负毫秒整数" in result["reasons"][0]


def _make_aligned_history(interval_ms, direction, end_time, count=60):
    rows = []
    for index in range(count):
        close_time = end_time - (count - index - 1) * interval_ms
        price = 100 + index if direction == "bullish" else 200 - index
        rows.append({
            "open_time": close_time - interval_ms + 1,
            "close_time": close_time,
            "open": price,
            "high": price + 1,
            "low": price - 1,
            "close": price,
            "volume": 1000,
        })
    return rows


def test_analyze_holds_when_higher_timeframe_conflicts(monkeypatch):
    patch_analysis(monkeypatch)
    now = int(time.time() * 1000)
    base_interval = 5 * 60_000
    higher_interval = 15 * 60_000
    base_end = (now // base_interval) * base_interval - 1
    higher_end = ((base_end + 1) // higher_interval) * higher_interval - 1
    base = _make_aligned_history(base_interval, "bullish", base_end)
    higher = _make_aligned_history(higher_interval, "bearish", higher_end)

    result = TradingEngine().analyze(
        "BTCUSDT", base, interval="5m",
        current_time=now,
        timeframe_klines={"15m": higher},
    )
    assert result["status"] == "hold"
    assert "冲突" in result["reasons"][0]


def test_analyze_includes_aligned_higher_timeframe_confirmation(monkeypatch):
    patch_analysis(monkeypatch)
    now = int(time.time() * 1000)
    base_interval = 5 * 60_000
    higher_interval = 15 * 60_000
    base_end = (now // base_interval) * base_interval - 1
    higher_end = ((base_end + 1) // higher_interval) * higher_interval - 1
    base = _make_aligned_history(base_interval, "bullish", base_end)
    higher = _make_aligned_history(higher_interval, "bullish", higher_end)

    result = TradingEngine().analyze(
        "BTCUSDT", base, interval="5m",
        current_time=now,
        timeframe_klines={"15m": higher},
    )
    assert result["status"] == "success"
    assert result["multi_timeframe"]["status"] == "success"
    assert result["multi_timeframe"]["timeframes"]["15m"]["direction"] == "bullish"


def test_analysis_includes_current_lookahead_safe_market_regime(monkeypatch):
    patch_analysis(monkeypatch)
    expected = {
        "index": 99,
        "regime": "bullish_normal",
        "trend": "bullish",
        "volatility": "normal",
        "atr_ratio": 0.01,
    }
    monkeypatch.setattr(
        trading_engine_module,
        "classify_market_regimes",
        lambda klines: {
            "status": "success",
            "classifier_version": "market_regime_v1",
            "regimes": [expected],
        },
    )
    result = TradingEngine().analyze("BTCUSDT", make_klines())
    assert result["status"] == "success"
    assert result["market_regime"] == "bullish_normal"
    assert result["market_regime_version"] == "market_regime_v1"
    assert result["market_regime_evidence"] == expected


def test_apply_strategy_parameters_cannot_change_account_risk_controls():
    engine = TradingEngine()
    original_balance = engine.paper_trader.balance
    original_delay = engine.max_market_data_delay
    applied = engine.apply_strategy_parameters({
        "trend_short_period": 10,
        "trend_long_period": 30,
        "atr_period": 10,
        "volume_period": 15,
        "atr_multiplier": 1.8,
        "min_risk_reward_ratio": 1.5,
        "min_altcoin_risk_reward_ratio": 2.0,
    })
    assert applied["status"] == "applied"
    assert engine.trend_short_period == 10
    assert engine.trend_long_period == 30
    assert engine.atr_multiplier == pytest.approx(1.8)
    assert engine.paper_trader.balance == original_balance
    assert engine.max_market_data_delay == original_delay
    with pytest.raises(ValueError, match="禁止修改"):
        engine.apply_strategy_parameters({"max_market_data_delay": 999})
    with pytest.raises(ValueError, match="长期趋势周期"):
        engine.apply_strategy_parameters({
            "trend_short_period": 40, "trend_long_period": 20,
        })


def test_analysis_includes_non_executable_liquidity_sweep_context(monkeypatch):
    patch_analysis(monkeypatch)
    expected = {
        "status": "success",
        "signal": "bearish_sweep",
        "lookahead_safe": True,
        "executable_signal": False,
    }
    monkeypatch.setattr(
        trading_engine_module,
        "analyze_liquidity_sweep",
        lambda klines: expected,
    )
    result = TradingEngine().analyze("BTCUSDT", make_klines())
    assert result["status"] == "success"
    assert result["liquidity_sweep"] == expected


def test_execute_rejects_portfolio_budget_before_order_intent_registration(monkeypatch):
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 93.5,
        "take_profit": 110,
    }
    monkeypatch.setattr(
        engine.portfolio_risk_manager,
        "evaluate",
        lambda *args, **kwargs: {
            "allowed": False,
            "breaches": ["gross_exposure_limit"],
        },
    )
    registered = []
    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100.05,
        entry_timestamp=time.time(),
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
        order_registered_callback=lambda **kwargs: registered.append(kwargs),
    )
    assert result["status"] == "rejected"
    assert result["portfolio_risk"]["allowed"] is False
    assert registered == []
    assert trader.position is None


def test_execute_rejects_second_position_before_order_intent_registration():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    trader.open_position(
        "BTCUSDT", "long", 0.01, 100, 95,
        take_profit=110,
    )
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "ETHUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 95,
        "take_profit": 110,
    }
    registered = []
    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100,
        entry_timestamp=time.time(),
        entry_symbol="ETHUSDT",
        order_book=make_order_book("ETHUSDT"),
        order_registered_callback=lambda **kwargs: registered.append(kwargs),
    )
    assert result["status"] == "rejected"
    assert "单仓位规则" in result["reason"]
    assert registered == []



def _active_market_event(now_ms, event_id="macro-cpi"):
    return {
        "event_id": event_id,
        "event_type": "macro",
        "severity": "critical",
        "title": "高影响宏观数据公布",
        "start_time_ms": now_ms - 1_000,
        "end_time_ms": now_ms + 60_000,
        "symbols": [],
        "market_wide": True,
        "source": "test-feed",
    }


def test_market_event_filter_blocks_analysis_during_high_impact_window(monkeypatch):
    patch_analysis(monkeypatch)
    now_ms = int(time.time() * 1000)
    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [_active_market_event(now_ms)],
        updated_at_ms=now_ms,
    )
    engine = TradingEngine(market_event_filter=event_filter)

    result = engine.analyze(
        "BTCUSDT",
        make_klines(now_ms - 1_000),
        current_time=now_ms,
    )

    assert result["status"] == "hold"
    assert result["decision"] == "HOLD"
    assert "高影响市场事件风险窗口" in result["reasons"][0]
    assert result["details"]["events"][0]["event_id"] == "macro-cpi"
    assert engine.paper_trader.position is None


def test_execute_rechecks_market_events_after_analysis(monkeypatch):
    patch_analysis(monkeypatch)
    now_ms = int(time.time() * 1000)
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = engine.analyze(
        "BTCUSDT",
        make_klines(now_ms - 1_000),
        current_time=now_ms,
    )
    assert analysis["status"] == "success"

    event_filter = MarketEventRiskFilter(clock=lambda: now_ms)
    event_filter.replace_events(
        [_active_market_event(now_ms, event_id="exchange-halt")],
        updated_at_ms=now_ms,
    )
    engine.market_event_filter = event_filter

    result = engine.execute(
        analysis,
        entry_price=100,
        entry_timestamp=now_ms,
        entry_symbol="BTCUSDT",
        order_book=make_order_book(mid=100),
    )

    assert result["status"] == "rejected"
    assert "高影响市场事件风险窗口" in result["reason"]
    assert result["market_event_risk"]["events"][0]["event_id"] == "exchange-halt"
    assert trader.position is None


def test_paper_decision_timestamp_is_normalized_when_quote_uses_milliseconds():
    trader = PaperTrader(fee_rate=0, slippage_rate=0)
    engine = TradingEngine(paper_trader=trader)
    analysis = {
        "status": "success",
        "symbol": "BTCUSDT",
        "decision": "LONG",
        "is_altcoin": False,
        "short_approved": False,
        "current_price": 100,
        "atr": 1,
        "stop_loss": 93.5,
        "take_profit": 110,
    }
    registered = []
    entry_timestamp_ms = int(time.time() * 1000)

    def register(**kwargs):
        registered.append(kwargs)
        return {
            "order_id": "timestamp-unit-test",
            "version": 1,
            "fill_event_id": "timestamp-unit-test:fill",
        }

    result = engine.execute(
        engine._seal_analysis(analysis),
        entry_price=100.05,
        entry_timestamp=entry_timestamp_ms,
        entry_symbol="BTCUSDT",
        order_book=make_order_book(),
        order_registered_callback=register,
    )

    assert result["status"] == "executed"
    context = registered[0]["decision_context"]
    assert context["decision_timestamp_unit"] == "s"
    assert context["decision_timestamp"] == pytest.approx(
        entry_timestamp_ms / 1000
    )
