# Paper CLOSE 决策上下文采集器：架构与安全设计

## 状态与范围

本文件是实现前设计，不修改交易代码、数据库、Paper 成交模拟、策略、执行参数或运行服务。当前 CLOSE intent 继续使用 schema v1；现有 validator 对 CLOSE 缺少决策上下文时明确拒绝为 `close_context_missing`。流动性评级继续为 `unrated`。

本设计只解决一个问题：在不延迟、不阻断、不改变任何必要平仓行为的前提下，为未来 CLOSE 订单提供可验证的决策时市场上下文。它不授权启用 CLOSE v2、不授权聚合发布、不授权 VPS 部署。

## 当前代码边界

当前 `PaperTradingService._make_close_order_callback` 在原子注册订单时只持久化：

- `intent_type=CLOSE`、symbol、position side、quantity；
- close reason；
- position identity。

`close_position(exit_price, reason)` 在调用注册回调时仅有 exit price/reason。exit price 是用于模拟平仓成交的价格，不能被解释成决策时 arrival mid。

紧急平仓路径可取得公开 REST quote，但单一 quote 不包含完整 orderbook、spread、双边 depth 或 market-regime classifier version；不能把该 quote 冒充完整 CLOSE 决策上下文。部分平仓路径也必须保持原有订单/持仓原子性和 position identity 约束。

## 设计原则（强制）

1. **风险退出优先**：证据采集绝不能成为平仓成功的前置条件。provider 缺失、超时、抛异常、数据过期或格式不合法时，平仓仍按原有路径执行。
2. **best-effort、fail-closed evidence**：provider 失败只导致该 CLOSE intent 保持 legacy / not-calibratable 状态；不得写入半套上下文或伪造默认值。
3. **禁止价格混淆**：`exit_price`、模拟成交价、止盈价、止损价、最近成交价均不能代替 arrival mid。
4. **显式依赖注入**：上下文只能来自构造时显式注入的 `close_context_provider`；不得在回调中读取未知全局变量、隐式单例或临时拼接缓存。
5. **原子绑定**：若将来允许 CLOSE 可校准 intent，完整上下文必须和 CLOSE intent 一起写入现有原子订单/intent 注册事务，并纳入 payload hash；不得先写订单再异步补写上下文。
6. **账户与持仓隔离**：provider 输入必须明确 symbol、position side、close order quantity、reason 和决策时刻；不得读取或返回其他账户数据。intent 必须绑定当前 position identity。
7. **只读市场输入**：provider 不得拥有下单、撤单、账户资金或交易授权；只能读取公开市场数据或已验证的只读市场快照。
8. **不改变 legacy 行为**：provider 未配置时，完全沿用现有 CLOSE v1 注册行为。

## Provider 接口建议

未来实现可采用同步、显式注入的接口，概念上：

```python
close_context_provider(
    *,
    symbol: str,
    position_side: str,
    close_side: str,
    quantity: Decimal,
    reason: str,
    decision_timestamp_ms: int,
) -> CloseContextResult
```

返回值必须是单一、不可变的快照对象，而不是多个可独立更新的字段。至少包含：

- decision context version、决策时间戳及单位；
- arrival mid 与其可审计来源；
- market regime 与 classifier version；
- orderbook snapshot timestamp、单位及 age；
- spread、bid depth、ask depth；
- 来自可信 Binance exchangeInfo 适配器的合约元数据及 quote asset；
- provider/source version 和快照生成时间。

接口名称和具体数据类在实现 PR 中再冻结。本设计不要求 provider 自行联网；优先复用已存在且有明确时间戳的只读市场数据源。若未来 provider 需要网络读取，必须单独审查超时、重试、限流、数据源和失败语义，不能在平仓回调内增加不可控等待。

## 采集与注册顺序

未来代码应遵循以下顺序：

1. 检查现有 account lease、position、close order guard 等安全条件，保持现有执行顺序。
2. 读取当前 position identity，并冻结本次 close 请求的 symbol、side、quantity、reason。
3. 尝试调用可选 provider，使用严格的最大等待预算；provider 不可用时立即走 legacy 分支。
4. 对返回值做本地纯函数验证：字段齐全、类型严格、时间单位明确、时间戳新鲜、regime/version 有界、spread/depth 合法、arrival mid 有效、quote asset 与可信合约元数据匹配。
5. 若完整验证成功，构造未来经单独批准的 CLOSE evidence intent；否则不保留任何部分字段，使用 legacy CLOSE intent。
6. 在同一个现有 SQLite 事务中原子写入 order、intent、SUBMITTED event 和 position close-order binding。
7. 按现有 PaperTrader 逻辑完成模拟成交和账户/订单/fill evidence 原子提交。

第 3–5 步任何异常均不得跳过第 6–7 步原有风险退出路径；不能因为研究上下文不可用而拒绝、推迟或要求人工确认正常止损、止盈、手动平仓或紧急平仓。

## CLOSE schema 与 validator 的后续独立闸门

当前 intent schema v2 已明确用于普通 OPEN；当前存储层与 validator 对 CLOSE 仍严格保持 v1 兼容。不得在本设计阶段把 OPEN v2 字段直接写进 CLOSE，也不得仅将 CLOSE schema version 改为 2 便宣称可校准。

实现前必须单独确定并评审：

- CLOSE 使用何种新的 schema version/字段约束；
- CLOSE notional 表示本次 close order 的目标 quote notional，且 quantity 必须是本次 close order quantity；
- close side 与原 position side、BUY/SELL order side 的映射；
- partial close 的多个订单分别固定自己的目标 notional；同一订单的 partial fills 继承同一目标 tier；
- provider snapshot、决策时间、order registration time、fill time 的时序约束；
- validator 对 CLOSE 的独立校验规则、可信 metadata 传入方式及拒绝原因；
- 旧 CLOSE v1 永远保持 `unavailable_legacy_schema` / `close_context_missing`，不回填、不推断。

只有独立 schema/validator PR、原子性测试和跨层集成测试全部通过后，才可讨论在 Paper-only 运行时启用采集。

## 必须覆盖的测试

### 风险退出不受证据采集影响
- provider 未配置：现有 manual/stop-loss/take-profit/emergency close 测试行为完全不变；
- provider 抛异常、超时、返回 None、返回非法对象：平仓仍按原有逻辑完成，intent 保持 legacy；
- provider 返回过期/未来时间戳、缺 regime version、无效 depth、错误 quote asset：不得成为可校准样本，平仓仍继续；
- exit price 与 arrival mid 不同：验证 intent 只使用 provider arrival mid，绝不使用 exit price 补齐。

### 订单、账户与证据一致性
- provider 成功时，完整 CLOSE 上下文与 intent hash 同事务提交；
- 注册事务失败时订单、intent、position binding 一起回滚；
- 成交事务失败时沿用现有 reconciliation-required 语义；
- partial close 多订单、多 fill、重复 event、cancel/fill race 和崩溃恢复；
- position identity 变化、账户不匹配、跨账户 metadata 访问全部 fail closed；
- v1 CLOSE、历史 intent 和历史 fill evidence 字节级不变。

### 不产生副作用
- provider 和 validator 不调用交易订单 API，不读取账户密钥；
- 不访问 research service，不写外部文件，不上传逐笔数据；
- 不改变 PaperTrader 的滑点/手续费假设、策略、风控、止损止盈和交易授权；
- 所有现有 CLOSE 路径回归测试通过。

## 明确不在本设计授权范围内

- 修改 CLOSE 生产写入路径或启用新的 CLOSE schema；
- 让缺少上下文的 CLOSE 变成可校准样本；
- 为采集证据增加会阻断平仓的网络调用；
- 将 Paper fill 当成市场真实成交；
- 生成/发布聚合快照、评级或跨服务数据；
- 部署 VPS、重启服务、改数据库权限、SSH/Caddy/systemd；
- 改变 Paper-only 或任何交易执行参数。

## 当前结论

OPEN v2 生产与独立 validator 的跨层验收已完成。下一项正确工作是先评审并冻结 CLOSE context provider 的接口、失败语义、schema 版本和原子事务要求，再另行实现。当前 CLOSE 路径保持原样，缺上下文的 CLOSE 继续明确排除在 notional-tier 校准之外。
