# Paper 订单目标名义金额与平仓决策上下文：证据 schema 设计

## 状态与范围

本文件是实现前设计，不修改 Paper 交易逻辑、不改变成交模拟、不启动服务、不访问 VPS。它只定义未来如何让订单级目标 notional 与每笔 fill 形成可验证的不可变关联，并补齐 CLOSE 订单上下文。

当前所有交易路径继续保持 Paper-only。未完成代码、迁移、回放与独立审查前，禁止将新字段用于聚合评级或跨服务报告；流动性质量继续为 `unrated`。

## 代码审查发现

当前普通 Paper 订单存储有三类关联：

- `paper_orders.quantity` 保存基础资产数量；
- `paper_order_intents` 保存订单级不可变 intent，带 payload SHA-256；
- `paper_fill_evidence` 的每笔 fill 通过 `order_id` 关联订单，且通过成交事件 ID 关联不可变订单事件。

开仓服务的注册回调已经收到 `quantity`、`entry_price` 和 `decision_context`，并将 arrival mid、market regime/version、盘口时间/年龄、spread 和 bid/ask depth 写入 OPEN intent；因此可在订单注册时固定订单目标 notional，而不需要从成交记录反推。

平仓注册回调目前只写入 `intent_type`、symbol、方向、数量、reason 和 position identity。它没有决策时间、arrival mid、regime/version 或订单簿快照上下文。当前平仓服务入口仅收到 exit price/reason，不能把 exit price 默认为 arrival mid，也不能伪造盘口上下文。

当前 intent schema version 为 1；fill evidence schema version 为 1。订单目标金额尚未作为不可变字段保存。订单数量是基础资产单位，不等于 quote notional。

## 目标数据模型

未来新订单使用 intent schema version 2。旧 v1 intent 和 fill evidence 永不原地改写；历史 v1 记录继续保留，但因缺少可信目标 notional，不参与 notional-tier 校准。

v2 intent 在现有字段之外，新增以下订单级字段：

| 字段 | 类型 | 语义与验证 |
|---|---|---|
| `target_notional_quote` | decimal-string | 注册时固定的订单目标 quote 名义金额，必须有限且大于 0 |
| `notional_quote_asset` | string | 来自已验证合约元数据的 quote asset，不得仅靠字符串猜测 |
| `notional_reference_price` | decimal-string | 计算目标 notional 使用的参考价格 |
| `notional_reference_price_kind` | enum | 固定为 `arrival_mid`；若无法取得可信 mid，不生成 v2 可校准订单 |
| `notional_reference_timestamp_ms` | integer | 参考 mid 的事件时间，必须与决策上下文/盘口快照时序一致 |
| `notional_calculation_version` | integer | 固定计算规则版本，当前提案为 1 |

计算规则固定为：

`target_notional_quote = order_quantity_base × notional_reference_price_quote_per_base`

使用 decimal 运算并保存规范化十进制字符串；禁止 binary float 作为签名 payload 的计算依据。必须满足：

- order quantity 与订单表 quantity 精确按现有精度规则一致；
- reference price 是决策时有效、未过期的 arrival mid，不是成交价、止盈价或事后行情；
- quote asset 由交易所合约元数据验证；当前 validator 对 fee asset 的限制仍独立适用；
- 参考时间不能晚于订单注册时间，盘口快照必须在允许的最大 age 内；
- 任何缺失、未知 quote asset、无效精度或无法证明的价格来源都 fail closed，不生成可用于 notional tier 的样本。

每笔 fill 继续通过 `paper_fill_evidence.order_id` → 不可变订单 → 不可变 v2 intent 关联。聚合时按订单 intent 的 `target_notional_quote` 分配 notional tier；同一订单的所有部分成交继承同一个订单目标 tier。绝不使用 `fill_quantity × fill_price` 推断订单目标档位。

## OPEN 采集路径

OPEN 注册回调已有 `quantity`、`entry_price` 和 `decision_context`。实现时必须：

1. 从经过校验的决策上下文读取 arrival mid 与其时间戳，不能直接把成交模拟价格当 arrival mid。
2. 使用经过验证的合约元数据确定 quote asset。
3. 计算并固定 v2 intent 的目标 notional 和参考价格元数据。
4. 在同一个订单/intent 注册事务中写入所有 v2 字段并计算 intent hash。
5. 若任何前置数据缺失，拒绝该订单进入“可校准证据”范围；不得以默认值、0 或 fill 价格补齐。

现有普通 OPEN intent 创建路径（不含完整决策上下文的手工部分开仓接口）不能自动升级为 v2 可校准样本。除非它也能提供同等强度的上下文，否则继续标记为旧/不可校准路径。

## CLOSE 采集路径

CLOSE 必须在创建订单之前获得独立、同步且新鲜的市场上下文：

- 决策时间及单位；
- arrival mid 及其来源；
- market regime 与 classifier version；
- 订单簿快照时间、单位和 age；
- spread、bid depth、ask depth；
- quote asset 与 notional reference metadata。

当前 `_make_close_order_callback` 没有这些输入。未来应通过显式的 close-context provider/参数传入已验证的市场快照；不能在回调里悄悄读取未知全局状态，也不能把用户传入的 exit price 充当 arrival mid。

上下文采集必须发生在订单注册前，且要绑定到同一个 CLOSE intent payload/hash。若快照缺失或过期，仍可按现有 Paper-only 行为处理平仓，但该订单不得被标记为 v2 可校准证据；若系统无法在不改变风险语义的情况下安全记录上下文，应保持 CLOSE 证据缺失并明确覆盖偏差，而不是阻断必要的风险退出。

## 原子性与幂等性要求

现有代码使用单一 SQLite 事务创建订单/intent，并在成交提交路径中原子更新账户、订单和 fill evidence。未来扩展必须维持该事务边界：

- 订单与 v2 intent 必须同事务提交；失败回滚后两者均不存在。
- 每笔 fill evidence 必须在同一事务内绑定已存在的订单及其 intent；不能出现无 intent 的可校准 fill。
- 部分成交、同一 event 重放、进程在提交前后崩溃、账户版本冲突、订单版本冲突、事务回滚都必须覆盖测试。
- intent payload hash 必须包含全部 v2 notional/context 字段；字段变更意味着 hash 不同。
- 订单注册后禁止更新 intent；禁止用新字段回填旧 intent 或重写历史 fill evidence。
- schema migration 只增加兼容能力，不重写历史数据；旧 v1 记录始终保持不可校准状态。

## Validator 与报告兼容策略

- validator 明确支持 intent schema v1 与 v2 两种版本。
- v1：保留当前校验语义；明确标记 `notional_tier_status=unavailable_legacy_schema`，不得用于按目标 notional 分组。
- v2：严格验证目标 notional、quote asset、参考价格种类/时间、数量乘价关系、上下文绑定和 intent hash；任一不符即拒绝。
- 聚合输入必须区分“旧 schema 不可分档”与“v2 证据验证失败”，不能把两者混为随机缺失。
- 校准分组只有在订单目标 tier 可验证时才允许加入；禁止退回按 fill notional 分档。
- 生产 k 门槛、裁剪/分箱、发布频率和误差标准仍未批准；此设计不授权生成聚合报告或评级。

## 必须实现的测试

1. OPEN v2：正确 arrival mid、quote asset、quantity，得到预期目标 notional 和 intent hash。
2. OPEN v2：缺失/过期 arrival mid、未知 quote asset、NaN/Infinity、bool、负数、精度边界、单位错误全部 fail closed。
3. CLOSE v2：有效快照成功绑定；无快照、过期快照、exit price 被错误当 mid、regime version 缺失全部不得成为可校准证据。
4. 手工/legacy OPEN 与历史 v1：保持兼容，但明确不可按目标 notional 分档。
5. 多笔 partial fills：所有 fill 继承同一订单目标 tier，fill notional 变化不影响分组。
6. 订单注册/intent hash/fill evidence 原子事务：故障注入和进程崩溃恢复测试。
7. 重放、重复 event ID、重复 fill、订单跨账户、intent 与订单数量/方向不一致测试。
8. 迁移前后旧数据行数、payload/hash、fill evidence 字节内容保持不变。
9. validator 对未知 schema、未知字段、quote asset 不一致和超大 payload 失败关闭。
10. 确认没有数据库外传、研究服务 DB 权限、交易 API、实盘路径或执行参数修改。

## 实施顺序与安全闸门

1. 先实现 schema v2 解析与兼容性测试，尚不改变生产写入路径。
2. 再实现 OPEN v2 采集，先使用离线/测试数据库验证原子性。
3. 单独设计并评审 CLOSE context provider；确保必要平仓不因研究证据采集而被阻断。
4. 完成数据库迁移、故障注入和 validator 测试后，才可讨论在 Paper-only 环境启用新证据采集。
5. 聚合发布器、公开快照、研究服务读取、VPS 部署均属于独立后续变更，必须单独审查与批准。

## 当前结论

订单目标 notional 可以从订单注册时的可信 arrival mid 与订单数量固定下来，并通过现有 order_id 关系安全关联所有 partial fills；不能从 fill notional 反推。OPEN 已具备大部分上下文输入；CLOSE 需要单独引入显式快照上下文 provider。当前阶段仅冻结 v2 设计，不修改执行路径，不生成/传输报告，不部署 VPS。
