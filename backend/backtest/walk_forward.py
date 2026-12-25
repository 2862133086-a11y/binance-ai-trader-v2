"""按时间顺序执行滚动窗口回测，降低单段历史过拟合风险。"""

from backend.backtest.backtest_engine import BacktestEngine
from backend.backtest.backtest_metrics import calculate_backtest_metrics


def run_walk_forward(
    prices,
    strategy_factory,
    warmup_candles=100,
    test_candles=500,
    step_candles=None,
    engine_config=None,
):
    """使用滚动训练预热窗口和独立测试窗口执行回测。

    warmup区间只提供指标计算历史，不允许开仓；
    测试区间按时间顺序运行，策略每折重新创建。
    """

    if not isinstance(prices, list) or len(prices) < 2:
        raise ValueError("prices必须是至少包含两根K线的列表")

    if not callable(strategy_factory):
        raise ValueError("strategy_factory必须可调用")

    for name, value in (
        ("warmup_candles", warmup_candles),
        ("test_candles", test_candles),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value <= 0
        ):
            raise ValueError(f"{name}必须是正整数")

    if step_candles is None:
        step_candles = test_candles

    if (
        isinstance(step_candles, bool)
        or not isinstance(step_candles, int)
        or step_candles <= 0
    ):
        raise ValueError("step_candles必须是正整数")

    if engine_config is None:
        engine_config = {}

    if step_candles < test_candles:
        raise ValueError(
            "step_candles不能小于test_candles，避免样本外测试窗口重叠和重复计入交易"
        )

    if not isinstance(engine_config, dict):
        raise ValueError("engine_config必须是字典")

    if len(prices) <= warmup_candles:
        raise ValueError("数据长度不足，无法形成测试窗口")

    folds = []
    test_start = warmup_candles
    fold_number = 1

    while test_start < len(prices) - 1:
        test_end = min(
            test_start + test_candles,
            len(prices),
        )
        warmup_start = max(
            0,
            test_start - warmup_candles,
        )
        warmup_count = test_start - warmup_start
        fold_prices = prices[warmup_start:test_end]

        strategy = strategy_factory()

        if not callable(strategy):
            raise ValueError("strategy_factory必须返回可调用策略")

        def fold_strategy(history):
            if len(history) <= warmup_count:
                return "hold"

            return strategy(history)

        engine = BacktestEngine(**engine_config)
        result = engine.run(
            fold_prices,
            fold_strategy,
        )
        metrics = calculate_backtest_metrics(result)

        folds.append({
            "fold": fold_number,
            "warmup_start": warmup_start,
            "test_start": test_start,
            "test_end": test_end,
            "warmup_candles": warmup_count,
            "test_candles": test_end - test_start,
            "result": result,
            "metrics": metrics,
        })

        fold_number += 1
        test_start += step_candles

    if not folds:
        raise ValueError("数据长度不足，无法形成有效测试折")

    return {
        "status": "success",
        "total_folds": len(folds),
        "warmup_candles": warmup_candles,
        "test_candles": test_candles,
        "step_candles": step_candles,
        "engine_config": dict(engine_config),
        "folds": folds,
    }
