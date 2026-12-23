import json
import pytest

from backend.trading.trade_logger import TradeLogger


def test_save_and_load_trade(tmp_path):
    """测试保存和读取交易记录。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    trade = {
        "symbol": "BTCUSDT",
        "side": "long",
        "net_pnl": 2.5,
        "balance": 202.5,
    }

    result = logger.save_trade(trade)

    assert result["symbol"] == "BTCUSDT"
    assert "recorded_at" in result

    history = logger.load_history()

    assert len(history) == 1
    assert history[0]["symbol"] == "BTCUSDT"
    assert history[0]["net_pnl"] == 2.5


def test_load_missing_file(tmp_path):
    """测试文件不存在时返回空列表。"""

    file_path = tmp_path / "missing.json"
    logger = TradeLogger(file_path)

    assert logger.load_history() == []


def test_save_multiple_trades(tmp_path):
    """测试连续保存多笔交易。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    logger.save_trade({
        "symbol": "BTCUSDT",
        "net_pnl": 2,
    })

    logger.save_trade({
        "symbol": "ETHUSDT",
        "net_pnl": -1,
    })

    history = logger.load_history()

    assert len(history) == 2
    assert history[0]["symbol"] == "BTCUSDT"
    assert history[1]["symbol"] == "ETHUSDT"


def test_corrupted_json_raises_error(tmp_path):
    """测试 JSON 文件损坏时明确报错。"""

    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        "{invalid json",
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()


def test_invalid_trade_raises_error(tmp_path):
    """测试无效交易记录不能保存。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.save_trade("invalid trade")


def test_nan_trade_raises_error(tmp_path):
    """测试禁止保存 NaN。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.save_trade({
            "symbol": "BTCUSDT",
            "net_pnl": float("nan"),
        })


def test_history_must_be_list(tmp_path):
    """测试历史文件顶层必须是列表。"""

    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        json.dumps({"symbol": "BTCUSDT"}),
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()
