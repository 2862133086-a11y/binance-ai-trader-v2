"""同一历史窗口上的多策略实验编排。

每套策略使用相同Walk-forward切分和回测成本配置。
本模块只生成对比报告，不自动挑选或部署策略。
"""

import copy

from backend.backtest.strategy_comparison import (
    compare_walk_forward_results,
)
from backend.backtest.walk_forward import run_walk_forward


def run_strategy_experiments(
    prices,
    strategy_factories,
    warmup_candles=100,
    test_candles=500,
    step_candles=None,
    engine_config=None,
):
    """运行至少两套策略的Walk-forward实验并生成公平对比。"""
    if (
        not isinstance(strategy_factories, dict)
        or len(strategy_factories) < 2
    ):
        raise ValueError("至少需要两套命名策略工厂")

    if engine_config is None:
        engine_config = {}
    if not isinstance(engine_config, dict):
        raise ValueError("engine_config必须是字典")
    if not isinstance(prices, list):
        raise ValueError("prices必须是历史K线列表")

    results = {}
    for name, factory in strategy_factories.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("策略名称必须是非空字符串")
        if not callable(factory):
            raise ValueError(f"{name}的策略工厂必须可调用")

        try:
            results[name] = run_walk_forward(
                prices=copy.deepcopy(prices),
                strategy_factory=factory,
                warmup_candles=warmup_candles,
                test_candles=test_candles,
                step_candles=step_candles,
                engine_config=dict(engine_config),
            )
        except Exception as error:
            raise ValueError(
                f"策略{name}的Walk-forward实验失败：{error}"
            ) from None

    comparison = compare_walk_forward_results(results)

    return {
        "status": "success",
        "experiments": results,
        "comparison": comparison,
        "selected_strategy": None,
        "deployment_authorized": False,
    }
