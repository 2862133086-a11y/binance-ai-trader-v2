"""人工审批后的现货策略Walk-forward回测Worker。

仅消费已批准的基线/候选策略版本和不可变同步数据集。
使用200 USDT研究账户、单仓、0.5%单笔风险、10%仓位上限、禁用做空；
不模拟永续保证金，也不晋级或部署策略。
"""

from copy import deepcopy

from backend.backtest.strategy_pipeline import run_registered_strategy_experiments


class StrategyResearchWorker:
    """将已批准研究队列作业交给统一Walk-forward流水线执行。"""

    def __init__(
        self,
        *,
        queue,
        strategy_registry,
        dataset_store,
        strategy_builders,
        fee_rate=0.001,
        slippage_rate=0.0005,
        warmup_candles=100,
        test_candles=500,
        minimum_folds=3,
        step_candles=None,
        regime_config=None,
        readiness_config=None,
        lease_seconds=86_400,
    ):
        if queue is None or strategy_registry is None or dataset_store is None:
            raise ValueError("必须提供研究队列、策略注册表和数据集存储")
        if not isinstance(strategy_builders, dict) or not strategy_builders:
            raise ValueError("strategy_builders必须是非空映射")
        if any(
            not isinstance(key, str) or not callable(value)
            for key, value in strategy_builders.items()
        ):
            raise ValueError("每个strategy_id必须映射到可调用的策略构建器")
        if isinstance(fee_rate, bool) or not isinstance(fee_rate, (int, float)) or not 0 <= fee_rate <= 0.01:
            raise ValueError("fee_rate必须在0到1%之间")
        if isinstance(slippage_rate, bool) or not isinstance(slippage_rate, (int, float)) or not 0 <= slippage_rate <= 0.02:
            raise ValueError("slippage_rate必须在0到2%之间")
        if isinstance(warmup_candles, bool) or not isinstance(warmup_candles, int) or warmup_candles < 2:
            raise ValueError("warmup_candles必须至少为2")
        if isinstance(test_candles, bool) or not isinstance(test_candles, int) or test_candles < 2:
            raise ValueError("test_candles必须至少为2")
        if isinstance(minimum_folds, bool) or not isinstance(minimum_folds, int) or minimum_folds < 2:
            raise ValueError("minimum_folds必须至少为2")
        if step_candles is not None and (
            isinstance(step_candles, bool)
            or not isinstance(step_candles, int)
            or step_candles < 1
        ):
            raise ValueError("step_candles必须是正整数")
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, int)
            or not 30 <= lease_seconds <= 86_400
        ):
            raise ValueError("lease_seconds必须在30到86400之间")
        if regime_config is not None and not isinstance(regime_config, dict):
            raise ValueError("regime_config必须是对象")
        if readiness_config is not None and not isinstance(readiness_config, dict):
            raise ValueError("readiness_config必须是对象")

        self.queue = queue
        self.registry = strategy_registry
        self.dataset_store = dataset_store
        self.strategy_builders = dict(strategy_builders)
        self.fee_rate = float(fee_rate)
        self.slippage_rate = float(slippage_rate)
        self.warmup_candles = warmup_candles
        self.test_candles = test_candles
        self.minimum_folds = minimum_folds
        self.step_candles = step_candles
        self.regime_config = deepcopy(regime_config or {})
        self.readiness_config = deepcopy(readiness_config)
        self.lease_seconds = lease_seconds

    def run_once(self, *, worker_id, now=None):
        """领取并执行一个已批准作业；没有作业时返回idle。"""
        job = self.queue.claim_next(
            worker_id=worker_id,
            lease_seconds=self.lease_seconds,
            now=now,
        )
        if job is None:
            return {"status": "idle", "worker_id": worker_id}

        job_id = job["job_id"]
        try:
            approval = job.get("approval")
            if not isinstance(approval, dict):
                raise ValueError("已批准研究作业缺少审批绑定")
            if approval.get("price_market") != "spot":
                raise ValueError("当前通用研究Worker只支持现货价格数据")
            strategy_id = approval["strategy_id"]
            builder = self.strategy_builders.get(strategy_id)
            if builder is None:
                raise ValueError(f"没有注册策略构建器：{strategy_id}")

            baseline_version = approval["baseline_version"]
            candidate_version = approval["candidate_version"]
            baseline = self.registry.get_version(strategy_id, baseline_version)
            candidate = self.registry.get_version(strategy_id, candidate_version)
            if baseline is None or candidate is None:
                raise ValueError("审批绑定的基线或候选策略版本已不存在")
            if baseline["config_sha256"] != approval["baseline_strategy_config_sha256"]:
                raise ValueError("基线策略配置哈希与审批绑定不一致")
            if candidate["config_sha256"] != approval["strategy_config_sha256"]:
                raise ValueError("候选策略配置哈希与审批绑定不一致")

            dataset_sha256 = approval["dataset_sha256"]
            dataset = self.dataset_store.load(dataset_sha256)
            if dataset is None:
                raise ValueError("审批绑定的数据集不存在或哈希校验失败")
            metadata = dataset["metadata"]
            if (
                metadata.get("symbol") != approval["dataset_symbol"]
                or metadata.get("interval") != approval["dataset_interval"]
            ):
                raise ValueError("数据集交易对/周期与审批绑定不一致")
            candles = dataset.get("candles")
            if not isinstance(candles, list) or not candles:
                raise ValueError("同步数据集没有K线")
            prices = []
            for index, candle in enumerate(candles):
                if not isinstance(candle, dict) or not isinstance(candle.get("spot"), dict):
                    raise ValueError(f"第{index + 1}根数据缺少现货K线")
                prices.append(dict(candle["spot"]))

            pipeline_metadata = {
                "market": "spot",
                "symbol": metadata["symbol"],
                "interval": metadata["interval"],
                "start_time_ms": metadata["start_time_ms"],
                "end_time_ms": metadata["end_time_ms"],
                "source_dataset_sha256": dataset_sha256,
            }
            engine_config = {
                "initial_balance": 200.0,
                "fee_rate": self.fee_rate,
                "slippage_rate": self.slippage_rate,
                "risk_percent": 0.005,
                "max_position_percent": 0.10,
                "stop_loss_percent": 0.02,
                "allow_short": False,
                "min_risk_reward_ratio": 1.5,
                "min_altcoin_risk_reward_ratio": 2.0,
            }
            experiment = run_registered_strategy_experiments(
                registry=self.registry,
                strategy_id=strategy_id,
                versions=[baseline_version, candidate_version],
                prices=prices,
                dataset_metadata=pipeline_metadata,
                strategy_builder=builder,
                created_by=worker_id,
                warmup_candles=self.warmup_candles,
                test_candles=self.test_candles,
                step_candles=self.step_candles,
                engine_config=engine_config,
                minimum_folds=self.minimum_folds,
                regime_config=self.regime_config,
                readiness_config=self.readiness_config,
            )
            records = experiment.get("registry_records")
            if not isinstance(records, list) or len(records) != 2:
                raise ValueError("Walk-forward流水线没有为基线和候选版本分别登记实验")
            experiment_ids = [
                record.get("experiment_id")
                for record in records
                if isinstance(record, dict)
            ]
            if len(experiment_ids) != 2 or any(
                not isinstance(item, str) or not item for item in experiment_ids
            ):
                raise ValueError("Walk-forward实验登记缺少有效experiment_id")

            result_payload = {
                "strategy_id": strategy_id,
                "baseline_version": baseline_version,
                "baseline_strategy_config_sha256": baseline["config_sha256"],
                "strategy_version": candidate_version,
                "strategy_config_sha256": candidate["config_sha256"],
                "dataset_sha256": dataset_sha256,
                "pipeline_dataset_sha256": experiment["dataset_sha256"],
                "price_market": "spot",
                "experiment_ids": experiment_ids,
                "experiment_run_id": experiment["experiment_run_id"],
                "comparison": experiment["comparison"],
                "promotion_readiness": experiment["promotion_readiness"],
                "market_regime_summary": experiment["market_regime_summary"],
                "selected_strategy": None,
                "automatic_strategy_update": False,
                "deployment_authorized": False,
                "strategy_promotion_authorized": False,
            }
            completed = self.queue.complete(
                job_id,
                worker_id=worker_id,
                result=result_payload,
            )
            return {
                "status": "completed",
                "job_id": job_id,
                "experiment_run_id": experiment["experiment_run_id"],
                "result": completed["result"],
            }
        except Exception as error:
            reason = f"{type(error).__name__}: {str(error)[:500]}"
            try:
                failed = self.queue.fail(
                    job_id,
                    worker_id=worker_id,
                    reason=reason,
                )
                return {
                    "status": "failed",
                    "job_id": job_id,
                    "reason": reason,
                    "queue_status": failed["status"],
                }
            except Exception as lease_error:
                return {
                    "status": "lease_lost",
                    "job_id": job_id,
                    "reason": reason,
                    "lease_error": f"{type(lease_error).__name__}: {str(lease_error)[:300]}",
                }
