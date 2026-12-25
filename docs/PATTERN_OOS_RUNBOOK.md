# 最近两年形态误报评估运行手册

## 前置条件

- 先将 Binance 公开已收盘 K 线写入 `data/market_history.sqlite3`，每个市场/交易对/周期独立归档。
- 每个评估序列必须覆盖最近730天，K线按时间连续、无重复、无缺口；CLI会分页读取最近两年并拒绝不足覆盖或有缺口的数据。
- 目前仓库不包含任何市场SQLite/Parquet/CSV历史数据文件，因此CI只验证评估程序，不代表已经有真实两年样本外结果。

## 单交易对运行示例

```bash
python -m backend.backtest.pattern_oos_cli \
  --market futures \
  --symbol BTCUSDT \
  --interval 5m \
  --pattern all \
  --database data/market_history.sqlite3 \
  --lookahead-bars 12 \
  --min-train 500 \
  --test-size 100 \
  --embargo-bars 12 \
  --round-trip-cost-bps <point-in-time round-trip cost proxy> \
  --funding-cost-r <per-trade funding cost in R>
```

可将输出重定向保存为按交易对、周期、数据窗口和参数版本命名的JSON报告。至少分别评估BTC/ETH等主流币；山寨币需单独分层，不得将其结果混合后掩盖尾部风险。

## 报告审查项目

1. 每种形态的OOS候选数量、TP/FP/FN/TN、precision、recall、假突破率及Wilson 95%置信区间。
2. 方向性precision/recall、方向混淆矩阵与中性未来窗口占比；不得把“大幅波动事件覆盖”误称为方向预测准确率。
3. 分趋势/震荡及高低波动状态检查样本量和误报率；空样本分组不应填零。
4. 核对真实历史手续费等级、点差、滑点、资金费结算和延迟；固定成本参数只是占位代理，不能直接验收。
5. 与无形态基线、随机/简单趋势基线比较；进行多重检验校正，报告所有尝试过的形态与参数，不得只挑表现最好者。
6. 形态只作为趋势、市场结构、波动率、成交量、流动性、订单流和组合风控的辅助证据，不得单独触发交易。

`research_gate=eligible_for_human_review` 仅代表达到最低研究门槛，不是盈利证明，也不会自动启用策略。
