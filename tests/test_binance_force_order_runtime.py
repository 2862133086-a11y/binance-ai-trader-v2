from backend.market_data import binance_force_order_runtime


def test_force_order_runtime_is_disabled_by_default(capsys):
    result = binance_force_order_runtime.main(environ={})
    captured = capsys.readouterr()
    assert result == 2
    assert '"status": "disabled"' in captured.out
