AI Trading Strategy

AI 智能交易策略中心，负责市场分析、交易信号识别、策略决策和动态止损管理。

核心分析指标

1. 市场结构识别
2. ATR 波动率分析
3. 支撑位与阻力位识别
4. 成交量分析
5. 流动性识别
6. 趋势与震荡市场识别
7. 多周期行情分析
8. 订单簿价差、深度和预估成交滑点分析
9. 实时模拟交易与历史回测共用的规则策略分析
10. 山寨币急涨、成交量异常、冲高衰竭和潜在反转研究评分

交易策略

1. 做多信号识别
2. 做空信号识别
3. 观望信号识别
4. 动态止损
5. 动态止盈
6. 风险收益比评估
7. 订单簿流动性过滤
7. 极端行情识别
8. 暴涨后买盘衰竭与反转确认

交易原则

1. 同一时间原则上只允许一个持仓。
2. 止损距离决定仓位大小。
3. 做多止损参考结构低点和 ATR 缓冲。
4. 做空止损参考结构高点和 ATR 缓冲。
5. 山寨币必须使用小仓位。
6. 做空必须经过严格的趋势和流动性审核。
7. 止损后先观察，不立即反手。
8. 市场结构不明确时允许观望。
9. 不允许为了提高交易频率而降低信号标准。
10. 不允许使用尚未确认的未来数据进行历史回测。
11. 极端暴涨不代表立即做空，必须等待买盘衰竭和反转确认。

极端行情识别

重点研究以下情况：

* 山寨币短时间异常暴涨。
* 单根 K 线涨幅远超正常 ATR 波动。
* 成交量突然放大。
* 连续冲高失败。
* 主动买盘力量衰竭。
* 价格跌破短周期支撑并确认反转。

识别极端行情后，必须经过独立的风险审核，不允许仅凭暴涨信号直接开空。

策略验证

1. 历史回测
2. 不同市场环境测试
3. 模拟交易验证
4. 手续费和滑点测试
5. 最大回撤评估
6. 防止未来数据泄漏
7. 不同参数组合的稳定性测试

开发目标

建立一个能够识别市场环境、分析交易机会、评估风险并允许主动观望的 AI 智能交易策略系统。

策略必须经过历史回测和长期模拟交易验证，不能仅凭短期盈利判断策略有效性。


山寨币异常研究模块

`altcoin_anomaly.py` 使用已收盘K线计算：
- 短窗口价格急涨幅度。
- 相对历史成交量中位数的放量倍数。
- 最新K线的上影线比例和收盘位置。
- 泵升、衰竭观察和潜在反转阶段。

该模块区分 early_watch（早期价量异动）、pump_detected（急涨放量）、exhaustion_watch（冲高衰竭观察）和 reversal_confirmed（潜在反转确认），并输出透明评分。阈值是初始研究参数，尚未通过独立历史样本校准；模块不产生可执行做空信号。即使标记为反转确认，也必须重新经过 TradingEngine 的趋势、市场结构、波动率、支撑位和做空专项审核。


`altcoin_scanner.py` 将上述研究评分接入公开K线观察名单：既可扫描用户提供的观察名单，也可通过币安24小时公开统计筛选高流动性USDT山寨币，再顺序扫描最多50个交易对，返回分数排序的预警和24小时成交额背景。为控制公开REST接口调用量，仅对触发异动预警的候选币获取未平仓量变化和资金费率；普通候选币标记为not_requested。杠杆背景数据不可用时标记为partial，不会丢弃仍有效的K线异动预警。扫描器不会开仓、不会调用模拟交易执行接口，也不会把预警标记为可执行做空信号。当前已可根据币安USDT永续合约24小时统计自动筛选高流动性候选币；更严格的合约状态/上线时间筛选、链上数据、资金费率和未平仓量仍待接入。


公开市场扫描命令：

```bash
python -m backend.strategy.altcoin_scanner --interval 5m --limit 100 --max-symbols 20 --min-quote-volume 5000000
```

命令输出JSON研究报告，不会开仓或调用模拟交易执行接口。首次使用时应先以较小的 `--max-symbols` 验证公开行情连接和请求频率。


持续监控（默认每5分钟扫描一轮，按Ctrl+C安全停止）：

```bash
python -m backend.strategy.altcoin_monitor --interval-seconds 300 --max-symbols 20 --min-quote-volume 5000000
```

每轮结果会追加写入被Git忽略的 `data/altcoin_scan_history.jsonl`，默认单文件上限50MB并保留3份轮转备份。可加 `--once` 只运行一轮，或用 `--output` 指定日志文件。终端会输出每轮扫描摘要。监控器只读取公开行情并生成研究预警，不会开仓。


也可在GitHub仓库 **Actions** 页面手动运行 `Altcoin Public Market Scan`，设置周期、K线数量、扫描币种数和24小时成交额门槛。扫描结果会作为JSON报告保存为Actions Artifact（保留14天）。该工作流只访问公开行情，不需要交易密钥，也不会执行模拟或真实订单。


资金费率套利研究模块

`funding_rate_arbitrage.py` 提供独立的现货/USDT永续合约对冲收益估算，不与方向性趋势策略混用：

- 正预测资金费率：模拟现货多头 + 永续合约空头。
- 负预测资金费率：模拟现货空头 + 永续合约多头；必须显式确认现货借币可用，并计入借币利息。
- 结算次数根据交易所实际结算间隔、下一次结算时间和计划持有期计算，不假设所有合约都是8小时结算。
- 收益估算扣除两条腿开平仓共四次手续费、四次滑点、借币成本和基差风险准备金；预测资金费收入默认打五折。
- 资金费率必须是下一结算周期的预测值（小数形式），不能把历史已结算资金费率直接当成未来收益。当前模块是确定性计算器，不会自行预测资金费率，也不会自动获取现货借币额度。
- 数据超过30秒、时间戳位于未来、结算周期/下一结算时间不明、计划持有期内无结算，或成本后预期净收益不为正时，均返回HOLD。
- 输出的 `SIMULATED_CANDIDATE` 仅代表通过初步数学成本筛选，不是可执行交易信号。尚未覆盖基差突变、保证金和强平、借币召回、腿间成交失败、交易所故障等完整风险。

示例：

```python
from backend.strategy.funding_rate_arbitrage import (
    evaluate_funding_arbitrage,
)

result = evaluate_funding_arbitrage(
    symbol="BTCUSDT",
    spot_price=100000,
    perpetual_mark_price=100050,
    predicted_funding_rate=0.001,  # 0.1%，小数格式；必须是预测值
    funding_interval_hours=8,      # 必须来自合约实际规则
    next_funding_time_ms=next_funding_time_ms,
    data_timestamp_ms=data_timestamp_ms,
    now_ms=now_ms,
    holding_period_hours=8,
    notional_usdt=100,
    fee_rate=0.0002,
    slippage_rate=0.0001,
    basis_risk_buffer_rate=0.0002,
)
```

该计算器本身只做数学评估，不连接真实账户。独立的 `FundingArbitrageOrderStateMachine`、`FundingArbitrageExecutionCoordinator` 和 `FundingArbitragePaperTrader` 已提供纸面双腿订单状态跟踪、部分成交/拒单/超时处理、尾差与紧急退出成本记账，以及模拟风险触发平仓。它们仍不发送真实订单。完整自动模拟套利仍需可靠预测模型、实时借币来源、盘口级成交/冲击模型、保证金数据和持久化账户恢复机制。


### 资金费率套利研究服务

`funding_arbitrage_service.py` 将公开市场快照、独立预测快照和成本评估连接起来。预测必须显式提供交易对、下一期预测费率、时间戳和来源；预测过期、与交易对不匹配或缺失时一律 HOLD。负费率方向还要求同一份带来源、交易对、时间戳、可用状态和小时借币利率的现货借币确认对象；缺借贷利率或单独传入的利率与确认值不一致时一律 HOLD。服务只返回 research_only 研究结果，不调用模拟或真实开仓。


资金费率套利支持单次或多次结算。持有期覆盖多次结算时，必须为每个结算时间提供在入场时已生成、时间未过期且来源明确的独立预测快照；单个下一期预测值不会被重复外推。若任一结算缺少预测、时间错位、预测方向翻转或快照过期，一律 HOLD。多周期预测仍由外部来源提供，模型准确性尚未验证。历史预测与实际结算事件可存入SQLite，并通过入场时点(as-of)查询构造防前视回测信号。


### 资金费率预测基线（实验）

`funding_rate_forecast.py` 新增历史资金费率EWMA研究基线：至少需要5条按时间递增的已结算样本，拒绝预测时点之后的数据、过期历史和无效费率；只输出一个目标结算事件的预测快照，不会将下一期费率外推到多个周期。来源标记为 `ewma_baseline_v1`，目前没有经过完整样本外校准，默认不具备自动交易资格。

`backend/backtest/funding_rate_forecast_metrics.py` 可将每个预测快照与实际结算费率对齐，输出MAE、RMSE、平均偏差、方向准确率和按来源分组的结果。多次预测同一结算事件会分别计样本，并同时报告独立目标事件数，避免把预测快照数量误认为独立样本数量。

多时间周期趋势确认

- 普通模拟运行器默认按基础周期加载更高周期已收盘K线：5m确认15m/1h，15m确认1h/4h，1h确认4h/1d。
- 任一高周期缺失、过期、时间错位或趋势方向冲突时，交易引擎返回HOLD；不使用尚未收盘K线，也不把未来高周期数据回填到基础周期。
- 可通过 `PAPER_RUNTIME_CONFIRMATION_INTERVALS` 显式覆盖确认周期。该过滤器只用于方向一致性，不代表策略已经过样本外盈利验证。


实时市场环境标签

TradingEngine会将已收盘K线交给无未来数据的市场环境分类器，输出趋势方向与相对历史ATR波动水平（bullish/bearish/sideways × high/normal/low）。预热不足时标记warmup；该标签目前用于分析、复盘和后续策略分层，不单独触发开仓，也不替代动态止损。

盘口深度失衡

订单簿分析现在同时计算中间价上下0.5%价格带内的买盘/卖盘名义深度，以及标准化失衡值 (bid_depth - ask_depth) / (bid_depth + ask_depth)。结果标记为盘口快照指标，不冒充主动成交订单流；尚未校准前只作为研究字段，不单独产生交易方向。


策略版本与实验治理

`backend.strategy.registry.StrategyRegistry`提供SQLite策略注册表：候选参数以规范JSON和SHA-256不可变保存；人工审批者必须提供当前激活版本进行CAS晋级；可显式回滚到历史版本；晋级、回滚和候选创建均写审计事件。实验记录绑定精确策略版本和数据集SHA-256。注册表不会自动选择或激活策略，AI不能绕过人工审批。


流动性扫单/假突破研究

`liquidity_sweep.py`使用当前K线之前已经确认的摆动高低点，检测上破后收回或下破后收回，并结合影线比例和放量条件输出研究标签；同时将相近的已确认摆动高低点聚合为等高/等低流动性簇，返回价格带、点数及确认时间，并识别对簇区域的扫荡。它不会把尚未确认的摆动点用于当前信号，也不会生成可执行订单。当前仍是单根K线形态的研究初版，未覆盖逐笔路径、订单簿变化、多根K线回收确认或真实主动成交队列；参数需通过独立历史样本验证误报率和收益分布。


策略注册表命令行

使用 `python -m backend.strategy.registry_cli --database data/strategy_registry.sqlite3` 管理策略候选和实验。候选配置从JSON文件读取；晋级必须提供具名审批人、理由及当前激活版本CAS；回滚必须指定当前版本和目标历史版本。示例：

```bash
python -m backend.strategy.registry_cli candidate --strategy-id trend --config-json candidate.json --created-by researcher
python -m backend.strategy.registry_cli list --strategy-id trend
python -m backend.strategy.registry_cli promote --strategy-id trend --version 2 --approved-by operator --expected-active-version 1 --reason "manual review passed"
python -m backend.strategy.registry_cli rollback --strategy-id trend --version 1 --approved-by operator --expected-active-version 2 --reason "performance regression"
```

命令只修改策略注册表，不会在运行中的PaperTradingRuntime热加载参数；激活新版本后需按部署流程受控重启模拟运行器。CLI不会连接实盘账户。


### AI复盘假设与人工审批研究队列

`backend.trading.ai_review_report.generate_ai_review_report`输出的候选实验现在包含finding_id、基线样本量/平均R/净盈亏和原始trade evidence_refs。`backend.strategy.research_queue.StrategyResearchQueue`可将候选导入SQLite研究队列：报告哈希和候选内容生成幂等job_id；队列校验证据引用确实存在于报告中，并拒绝任何`auto_apply=true`或允许自动修改策略的报告。

作业初始状态为`proposed`，只有具名人工审批者才能批准进入回测。审批时必须引用已存在且哈希有效的StrategyRegistry策略版本，以及已保存且哈希校验通过的同步数据集版本；同时明确选择spot或perpetual价格序列。Worker通过有期限租约领取作业，过期租约可被其他worker重新领取；失败作业只能由具名人员重新排队。所有状态变化写入带payload哈希的审计事件。

完成回测时，结果必须匹配审批的策略ID/版本/配置哈希、数据集哈希和行情市场，并显式声明`automatic_strategy_update=false`、`deployment_authorized=false`。该队列提供可审计的研究工作流基础，但当前不内置通用策略构建器或自动回测worker；回测执行仍由受控调用方完成。它不会修改策略注册表、晋级策略或连接交易账户。


## 山寨币扫描合约资格预筛

山寨币扫描CLI默认在扫描前读取一次公开exchangeInfo，要求合约为TRADING状态的USDT永续，且公开上线时间至少达到30天；未知上线时间、非交易状态和非USDT永续不会进入扫描候选。可通过 `--minimum-listing-age-days` 调整初始门槛。扫描结果会附带上市天数、合约状态和合约类型。

该30天门槛是保守初始筛选参数，不是经独立样本校准的普适阈值。公开元数据不代表账户保证金/杠杆资格，也不能识别操纵、虚假流动性或大户行为。若exchangeInfo不可用，CLI扫描fail closed，不会绕过资格过滤继续扫描。


## AggTrade主动订单流诊断

`analyze_aggressive_order_flow`根据归一化公开aggTrade计算主动买入和主动卖出的名义金额、占比及有符号失衡。Binance `buyer_is_maker=true` 表示买方为被动方，因此卖方是主动成交方。可选 `price_change_pct` 只用于事后标记买压被吸收/卖压被承接等背景，传入后 `lookahead_safe=false`，不得当作决策时可用特征。

该诊断不构成交易信号。公开aggTrade可能包含RPI成交，无法拆分RPI，也不包含完整订单簿增量、撤单、隐藏流动性或自身订单回报。当前尚未自动加入所有回测和实时策略报告。


## 策略晋级/回滚的签名审批

StrategyRegistry默认启用审批认证。部署环境需通过 `PAPER_STRATEGY_APPROVER_KEYS` 配置审批人ID到独立随机密钥的JSON映射，每把密钥至少32字符，不同审批人不能复用密钥。候选创建、实验登记和只读查询不需要审批密钥；晋级/回滚没有有效签名时fail closed。

操作流程：

1. 审批人在受控环境中运行 `registry_cli sign-approval`，指定动作、策略、目标版本、预期当前版本、审批人和理由。
2. CLI使用该审批人的环境密钥生成HMAC签名。
3. 将签名随完全相同的参数提交给 `promote` 或 `rollback`。签名绑定上述所有字段，并受当前激活版本CAS保护，修改理由或目标版本后签名失效。

签名证明持有对应审批密钥，不等同于MFA或外部身份提供方认证。审批密钥必须由部署方保存在受控秘密管理系统中，不能交给AI研究worker；当前尚无多人投票、硬件密钥或密钥轮换工作流；注册表不提供无签名晋级的关闭开关。


## 图表形态研究模型

经典形态已建立研究规范，见 `CHART_PATTERN_MODELS.md`。首批包括对称/上升/下降三角形、头肩底/头肩顶、双底/双顶；第二阶段研究旗形、三角旗、楔形，以及上涨通道、下跌通道和水平通道。形态仅生成研究候选，必须使用已收盘K线和确认后的摆动点，突破确认、成交量/流动性过滤、动态止损和统一账户风险检查全部通过后，才可进入后续人工审批。当前尚未把这些形态声明为已实现或可执行策略。


### 上涨/下跌/水平价格通道研究检测

`backend.strategy.price_channel.analyze_price_channel` 使用已收盘K线和右侧确认后的摆动高低点分别拟合上下边界，检查边界平行度、独立触碰次数及ATR归一化缓冲，输出 rising/falling/horizontal 通道类别和 inside_channel/upside_breakout/downside_breakout 标签。摆动点只有在确认K线早于当前最后一根K线时才参与拟合。模块只产生研究标签，不生成订单；阈值仍是初始参数，必须经过完整测试和样本外回测后才能评估策略价值。
