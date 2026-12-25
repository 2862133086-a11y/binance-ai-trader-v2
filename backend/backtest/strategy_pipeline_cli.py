"""从归档K线JSON运行注册策略版本的样本外对比。"""

import argparse
import json
from pathlib import Path

from backend.backtest.strategy_pipeline import run_registered_strategy_experiments
from backend.backtest.strategy_adapter import RuleBasedBacktestStrategy
from backend.strategy.registry import StrategyRegistry


def _load_json(path, label):
    def reject_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"JSON重复键：{key}")
            result[key] = value
        return result
    try:
        with Path(path).expanduser().open("r", encoding="utf-8") as stream:
            return json.load(
                stream,
                object_pairs_hook=reject_duplicates,
                parse_constant=lambda value: (_ for _ in ()).throw(
                    ValueError(f"非法JSON常量：{value}")
                ),
            )
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise ValueError(f"{label}文件读取失败：{error}") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description="策略注册版本Walk-forward样本外实验")
    parser.add_argument("--registry", default="data/strategy_registry.sqlite3")
    parser.add_argument("--strategy-id", required=True)
    parser.add_argument("--versions", required=True, help="逗号分隔的至少两个版本号")
    parser.add_argument("--prices-json", required=True, help="已归档K线数组JSON")
    parser.add_argument("--metadata-json", required=True, help="market/symbol/interval JSON对象")
    parser.add_argument("--created-by", required=True)
    parser.add_argument("--warmup-candles", type=int, default=100)
    parser.add_argument("--test-candles", type=int, default=500)
    parser.add_argument("--step-candles", type=int)
    parser.add_argument("--minimum-folds", type=int, default=3)
    parser.add_argument("--engine-config-json")
    parser.add_argument(
        "--regime-config-json",
        help="可选市场环境分类参数JSON",
    )
    parser.add_argument(
        "--readiness-config-json",
        help="可选人工复核门槛JSON",
    )
    args = parser.parse_args(argv)

    try:
        versions = [int(item.strip()) for item in args.versions.split(",") if item.strip()]
        prices = _load_json(args.prices_json, "prices")
        metadata = _load_json(args.metadata_json, "metadata")
        engine_config = (
            _load_json(args.engine_config_json, "engine_config")
            if args.engine_config_json else {"initial_balance": 200.0}
        )
        regime_config = (
            _load_json(args.regime_config_json, "regime_config")
            if args.regime_config_json else {}
        )
        readiness_config = (
            _load_json(args.readiness_config_json, "readiness_config")
            if args.readiness_config_json else {}
        )
        if not isinstance(prices, list) or not isinstance(metadata, dict):
            raise ValueError("prices必须是数组，metadata必须是对象")
        if not isinstance(engine_config, dict):
            raise ValueError("engine_config必须是对象")
        if not isinstance(regime_config, dict):
            raise ValueError("regime_config必须是对象")
        if not isinstance(readiness_config, dict):
            raise ValueError("readiness_config必须是对象")

        registry = StrategyRegistry(args.registry)
        result = run_registered_strategy_experiments(
            registry=registry,
            strategy_id=args.strategy_id,
            versions=versions,
            prices=prices,
            dataset_metadata=metadata,
            strategy_builder=lambda config: RuleBasedBacktestStrategy(**config),
            created_by=args.created_by,
            warmup_candles=args.warmup_candles,
            test_candles=args.test_candles,
            step_candles=args.step_candles,
            engine_config=engine_config,
            minimum_folds=args.minimum_folds,
            regime_config=regime_config,
            readiness_config=readiness_config,
        )
    except (ValueError, RuntimeError) as error:
        print(json.dumps({"status": "error", "reason": str(error)}, ensure_ascii=False))
        return 1

    print(json.dumps({
        "status": result["status"],
        "experiment_run_id": result["experiment_run_id"],
        "dataset_sha256": result["dataset_sha256"],
        "versions": result["versions"],
        "comparison": result["comparison"],
        "market_regime_summary": result["market_regime_summary"],
        "market_regime_attribution": result["market_regime_attribution"],
        "promotion_readiness": result["promotion_readiness"],
        "registry_records": result["registry_records"],
        "selected_strategy": None,
        "deployment_authorized": False,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
