# Paper CLOSE 上下文来源路径审计

## 目的与状态

本文件补充 `paper-close-context-provider-design.md` 的代码路径审计结果。仅文档，不修改任何运行路径。结论是：**目前不能安全地直接实现一个服务层 provider 并宣称覆盖全部 CLOSE 决策**，因为自动止损/止盈与手动/紧急平仓的输入来源不同。

## 已核实的实际调用链

### 自动止损/止盈

`PaperTrader.update_price(symbol, market_price, order_registered_callback=None)`：
1. 仅接收 symbol 和单一 market_price；
2. 使用该价格判断 stop-loss / take-profit；
3. 触发后调用 `order_registered_callback`，传入 symbol、position side、quantity、exit_price、reason；
4. 随后执行原有 close settlement。

当前 callback 没有 orderbook snapshot、arrival mid、regime/version、decision timestamp 等输入。该调用链不能在 callback 中还原这些信息。

### 手动平仓

`PaperTradingService.close_position(exit_price, reason)` 在订单注册时仅传入 position 信息、exit price 和 reason。没有决策时盘口上下文。

### 紧急平仓

`emergency_close_position` 会先读取公开 REST 单一报价，再调用普通 `close_position`。该报价服务于紧急 Paper 平仓参考价，不包含双边 orderbook、depth、spread 或 regime/version；不能据此构造完整 v2 校准上下文。

## 对后续实现的影响

1. **禁止在 `_make_close_order_callback` 内临时请求 orderbook 或 regime**。这会把网络延迟和外部服务可用性引入平仓注册关键路径，也可能取得晚于真实决策时刻的快照。
2. 自动止损/止盈若要采集决策时上下文，未来必须由上游行情/策略调用方在同一个市场事件中显式携带一份已形成的 immutable context；不能在触发后再补抓行情。
3. 上游 context 必须在不改变 stop-loss/take-profit 判断和执行语义的情况下传递。context 参数缺失或校验失败时，callback 必须走现有 legacy intent，平仓照常完成。
4. 手动平仓若调用方没有明确提供完整 context，继续走 legacy intent。
5. 紧急平仓不得为了凑齐证据而多做盘口请求、延迟退出或拒绝执行。单一 REST quote 只作为既有退出参考价，不能标记为 arrival mid。
6. 对自动、手动、紧急路径分别定义覆盖率分母和缺失原因。不得把成功采集的子集描述为全体 CLOSE，也不得将缺失视为随机缺失。

## 推荐实施切分

### A. 上游上下文传递（单独 PR）

- 先追踪真实 market-data update 的生产者，确认它是否已经持有与 `market_price` 同一事件时间的 orderbook snapshot 和 regime/version。
- 若有可信、同步且新鲜的上下文，则只新增可选、不可变的上下文参数传递；不在触发器内额外联网。
- 对没有完整上下文的调用者保持原函数行为。
- 对比改动前后 stop-loss/take-profit 决策、触发条件、订单注册顺序和结果，确保完全一致。
- 对每一个调用方显式测试 context missing/invalid 时正常平仓。

### B. CLOSE evidence schema 与 validator（单独 PR）

- 不复用 OPEN v2 的字段语义而忽略 close-specific side/quantity 约束。
- 先确定 CLOSE schema 版本、close-order target notional 语义、position side 与 order side 映射。
- 对部分平仓按每个 close order 固定 target notional，同一订单 partial fills 继承同一档位。
- 可信 quote-asset metadata、context、时间戳、hash 全部在 validator 中独立验证。
- 历史 CLOSE v1 不回填、不推断。

### C. 运行时启用（独立批准）

- 只有 A、B、原子事务测试、完整旧路径回归和 Paper-only 安全检查全部通过后，才讨论运行时启用。
- 任何 provider 异常都不得改变退出行为。
- VPS 部署、聚合发布、研究服务访问均不属于 A/B 的隐含授权。

## 必须的验收不变量

- 止损/止盈触发条件和执行结果与改动前一致。
- 手动、紧急平仓不因证据采集失败而延迟或失败。
- 没有 context 时，intent 保持 legacy，validator 不得升级为可校准样本。
- exit price、模拟 fill price、REST 单一 quote 均不得伪装成 arrival mid。
- 没有 callback 内部网络请求、账户数据读取、订单 API 调用或跨服务传输。
- order、intent、position binding、fill evidence 的现有原子事务和 reconciliation 语义不变。
- Paper-only 与全部交易参数不变。

## 当前结论

下一步不是直接实现 CLOSE v2。先审查并定位上游行情事件生产者，确认是否存在与止损/止盈决策同一时刻的可信盘口和 regime 上下文。若不存在，则应继续将该类 CLOSE 明确标记为证据不可用，而不是为提高覆盖率而在事后补抓或伪造数据。