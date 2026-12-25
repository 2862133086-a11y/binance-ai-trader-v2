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


def test_pipeline_report_is_written_atomically_as_complete_json(tmp_path):
    from backend.backtest.strategy_pipeline_cli import _build_report, _write_report_atomic

    result = {
        "status": "success",
        "experiment_run_id": "run-123",
        "strategy_id": "trend",
        "dataset_sha256": "a" * 64,
        "dataset_metadata": {"market": "spot", "symbol": "BTCUSDT", "interval": "1h"},
        "versions": [1, 2],
        "comparison": {"summaries": []},
        "market_regime_summary": {"lookahead_safe": True},
        "market_regime_attribution": {},
        "promotion_readiness": {},
        "registry_records": [],
    }
    report = _build_report(result)
    destination = tmp_path / "reports" / "walk-forward.json"
    destination.parent.mkdir()
    _write_report_atomic(destination, report)

    saved = json.loads(destination.read_text(encoding="utf-8"))
    assert saved["experiment_run_id"] == "run-123"
    assert saved["dataset_sha256"] == "a" * 64
    assert saved["selected_strategy"] is None
    assert saved["deployment_authorized"] is False
    assert saved["automatic_strategy_update"] is False
    assert list(destination.parent.iterdir()) == [destination]


def test_pipeline_report_rejects_nonfinite_json_values(tmp_path):
    from backend.backtest.strategy_pipeline_cli import _write_report_atomic

    destination = tmp_path / "report.json"
    try:
        _write_report_atomic(destination, {"metric": float("nan")})
    except ValueError as error:
        assert "写入失败" in str(error)
    else:
        raise AssertionError("non-finite JSON value was accepted")
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []
