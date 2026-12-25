# Backtest overfitting diagnostic

`backend.backtest.overfitting.evaluate_probability_of_backtest_overfitting`
implements a combinatorially symmetric cross-validation (CSCV) estimate of the
probability of backtest overfitting (PBO).

## Input contract

Supply 2–100 candidate strategies. Each candidate must provide a unique
`strategy_id` and a list of returns for the same 4–16 even number of
equal-duration, non-overlapping time slices. Returns must be finite numbers.
The caller is responsible for constructing the slices without look-ahead and
for deciding whether returns are net of fees, funding, borrow costs, slippage,
and market impact.

The evaluator enumerates half-slice in-sample/out-of-sample partitions. It
requires the first slice to be in-sample so each complementary pair is counted
once. For each split it selects the in-sample winner, ranks that winner among
all candidates on the out-of-sample half, and estimates PBO as the fraction of
splits where the selected winner ranks below the out-of-sample median. Exact
ties at the median contribute one half.

## Interpretation and limits

- A higher PBO indicates that in-sample winners frequently fall below the
  out-of-sample median within the supplied candidate universe.
- The result is conditional on the supplied strategies, slice boundaries,
  return definition, and candidate universe.
- It does not correct survivorship bias, data mining, changing market regimes,
  non-independent slices, or omitted execution costs.
- It is a diagnostic, not a profitability forecast or strategy ranking.
- The function never chooses a strategy, changes risk limits, promotes a
  candidate, or authorizes deployment. Promotion remains a separate manually
  governed process.


## Frozen candidate-universe evidence

Use `backend.backtest.candidate_universe.freeze_candidate_universe` to create a
deterministic snapshot before comparing or tuning candidates. The snapshot
binds the sorted candidate IDs and explicit exclusions to a dataset SHA-256,
UTC timestamp, source description, and inclusion rule. Persist the returned
snapshot with the experiment record. Before reusing it, call
`validate_candidate_universe` with the exact candidate IDs and dataset hash;
any drift or tampering is rejected.

This is a process control, not a statistical correction. The caller must build
the source universe point-in-time and include instruments that later delisted,
were suspended, removed, or became inactive. The snapshot explicitly reports
`survivorship_bias_corrected=false`; it cannot prove that the upstream source
was complete and is not integrated automatically into every research entry
point yet.


## Deflated Sharpe Ratio（DSR）

`backend.backtest.data_snooping.evaluate_deflated_sharpe_ratio`根据扣除交易成本后的周期收益、收益分布偏度/峰度，以及调用方估计的有效独立试验次数，估算多重试验调整后的Sharpe统计显著性。风险自由利率必须与收益使用相同周期单位。

- `effective_trials` 是有效独立试验次数，不应机械地把高度相关参数组合全部当作独立试验。
- 输入必须是净周期收益；调用方应先扣除手续费、滑点、资金费、借贷成本及其他相关费用。
- 输出的DSR概率不是未来盈利概率，不是策略晋级门槛，也不自动选择、晋级或部署策略。
- 短样本、非平稳市场、收益分布厚尾、有效试验次数估计偏差及候选池遗漏都会影响估计。
- DSR与CSCV/PBO互补，但不能替代点时资产全集、独立样本外验证和人工审查。


## 资金费率预测漂移诊断

`backend.backtest.funding_forecast_drift.evaluate_funding_forecast_drift`按实际结算事件的时间顺序，将样本分为较早基准窗口和最近窗口。每个目标结算只选用结算前最新可用的预测，避免同一结算事件的多个快照被重复计为独立事件。模块比较两段窗口的MAE和平均误差偏移；样本不足时返回 `insufficient_data`。

该功能只对已经发生的结算做事后监测，不会自动重训模型、修改风险参数或授权交易。不同预测提前量、市场制度变化和数据源变化可能影响窗口可比性；当前尚未接入长期运行监控和告警分发。


## Holm-Bonferroni多重检验校正

`backend.backtest.data_snooping.apply_holm_bonferroni`对调用方提交的固定假设检验家族执行Holm step-down校正，返回原顺序下的校正p值和拒绝结果，控制family-wise error rate。该方法适用于多候选策略/参数检验的保守多重比较控制。

调用方必须预先定义并完整登记检验家族，不能在看到结果后缩小家族或遗漏失败尝试。该校正不能修复候选池遗漏、幸存者偏差、时间泄漏或非独立样本，也不意味着经济收益显著；结果不自动晋级或部署策略。

## Walk-forward研究流水线集成

`run_registered_strategy_experiments`现将每个策略版本的非重叠样本外折收益送入DSR诊断，并在所有版本均有有效DSR结果时，对完整版本家族执行Holm校正。若某个版本样本不足或收益退化（例如所有折收益完全相同、无法计算Sharpe），整组Holm结果会标记为`insufficient_data`，不会只挑选可计算的子集进行校正。

当样本外折数为4至16之间的偶数时，流水线还会使用各版本相同的折收益运行CSCV/PBO；其他折数下PBO明确返回空值，不会擅自截断或重组折数据。完整报告和注册表实验指标会保留这些诊断结果。

此集成使用Walk-forward折收益作为周期样本，因此DSR的统计解释受折长、折间相关性和折收益定义影响。流水线不自动挑选策略、修改风险限制、晋级或部署；所有统计诊断仍需结合候选全集、成本净额、独立样本和人工审批解释。

### 当前流水线的试验家族边界

- Walk-forward流水线当前将`effective_trials`设为本次提交运行的策略版本数量，并在报告中标记`effective_trials_scope=strategy_versions_in_current_pipeline_run_only`。它不代表完整研究历史中的所有调参/策略尝试，历史未登记尝试可能使DSR显著性被高估。
- Holm校正家族明确标记为本次流水线提交的全部策略版本（`family_scope=all_strategy_versions_in_current_pipeline_run`），不是所有历史实验的完整全局检验家族。只有将所有探索性尝试纳入统一实验登记后，才能扩大该家族范围。
- PBO报告标记输入来自非重叠Walk-forward样本外折收益（`input_scope=non_overlapping_walk_forward_oos_fold_returns`）。这与经典CSCV对完整、等长、同一候选池时间切片的使用存在解释差异；不能把当前结果视为已经消除数据挖掘或幸存者偏差。
