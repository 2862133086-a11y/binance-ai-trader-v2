import json
import pytest

from datetime import datetime, timezone

from backend.trading.trade_logger import TradeLogger


def test_save_and_load_trade(tmp_path):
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
    file_path = tmp_path / "missing.json"
    logger = TradeLogger(file_path)

    assert logger.load_history() == []


def test_save_multiple_trades(tmp_path):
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
    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        "{invalid json",
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()


def test_invalid_trade_raises_error(tmp_path):
    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.save_trade("invalid trade")


def test_nan_trade_raises_error(tmp_path):
    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.save_trade({
            "symbol": "BTCUSDT",
            "net_pnl": float("nan"),
        })


def test_history_must_be_list(tmp_path):
    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        json.dumps({"symbol": "BTCUSDT"}),
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()


def test_load_nan_raises_error(tmp_path):
    """读取历史文件时禁止 NaN。"""

    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        '[{"symbol":"BTCUSDT","net_pnl":NaN}]',
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()


def test_load_infinity_raises_error(tmp_path):
    """读取历史文件时禁止 Infinity。"""

    file_path = tmp_path / "trade_history.json"
    file_path.write_text(
        '[{"symbol":"BTCUSDT","net_pnl":Infinity}]',
        encoding="utf-8",
    )

    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.load_history()


def test_recorded_at_cannot_be_overridden(tmp_path):
    """外部传入的记录时间不能覆盖系统时间。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    result = logger.save_trade({
        "symbol": "BTCUSDT",
        "net_pnl": 2,
        "recorded_at": "2000-01-01T00:00:00+00:00",
    })

    recorded_at = datetime.fromisoformat(
        result["recorded_at"]
    )

    assert recorded_at.tzinfo is not None
    assert recorded_at.utcoffset() == timezone.utc.utcoffset(
        recorded_at
    )
    assert result["recorded_at"] != "2000-01-01T00:00:00+00:00"


def test_nested_nan_trade_raises_error(tmp_path):
    """嵌套数据中也不能保存 NaN。"""

    file_path = tmp_path / "trade_history.json"
    logger = TradeLogger(file_path)

    with pytest.raises(ValueError):
        logger.save_trade({
            "symbol": "BTCUSDT",
            "metadata": {
                "price": float("nan"),
            },
        })
