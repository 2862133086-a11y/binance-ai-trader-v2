"""策略实验流水线CLI解析测试。"""

import json

from backend.backtest.strategy_pipeline_cli import _load_json


def test_pipeline_cli_json_loader_rejects_duplicate_keys(tmp_path):
    path = tmp_path / "data.json"
    path.write_text('{"symbol":"BTCUSDT","symbol":"ETHUSDT"}', encoding="utf-8")
    try:
        _load_json(path, "metadata")
    except ValueError as error:
        assert "重复键" in str(error)
    else:
        raise AssertionError("duplicate JSON key was accepted")


def test_pipeline_cli_json_loader_accepts_arrays(tmp_path):
    path = tmp_path / "prices.json"
    path.write_text(json.dumps([{"open": 1, "close": 1}]), encoding="utf-8")
    assert _load_json(path, "prices")[0]["open"] == 1
