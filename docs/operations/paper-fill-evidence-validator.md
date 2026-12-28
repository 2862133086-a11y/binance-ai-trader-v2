# Paper 成交证据严格验证器

## 目的与边界

`backend.backtest.paper_fill_evidence_validator` 是只读、纯内存验证器。调用方负责在 Paper 数据库原有 owner 身份下本地查询，并将 account-scoped join 的行传入验证器。验证器本身不打开 SQLite、不写数据库、不修改原始证据、不调用研究服务、不更新撮合/滑点参数，也不授权交易。

**禁止**给研究服务增加 Paper DB 读取权限，禁止把原始成交记录或账户历史上传到研究服务。验证和校准应在已有 Paper DB owner 的本地离线流程中执行；如以后需要展示，只能另行设计经过审查的 allowlisted 聚合报告。

## 本地查询输入

查询必须限定单一账户，并通过 intent 的账户键做等值连接。使用参数绑定，不要拼接账户键：

```sql
SELECT
    e.event_id,
    e.order_id,
    pe.order_id AS event_order_id,
    pe.created_at AS event_timestamp,
    e.account_key,
    i.account_key AS intent_account_key,
    i.schema_version AS intent_schema_version,
    i.intent_type,
    i.payload_json AS intent_payload_json,
    i.payload_hash AS intent_payload_hash,
    o.symbol,
    o.side,
    o.quantity AS order_quantity,
    e.fill_quantity,
    e.fill_price,
    e.fee,
    e.fill_timestamp,
    e.evidence_schema_version,
    e.decision_context_json
FROM paper_fill_evidence AS e
LEFT JOIN paper_order_events AS pe
  ON pe.event_id = e.event_id
LEFT JOIN paper_orders AS o
  ON o.order_id = e.order_id
LEFT JOIN paper_order_intents AS i
  ON i.order_id = e.order_id
 AND i.account_key = e.account_key
WHERE e.account_key = ?
ORDER BY e.fill_timestamp, e.event_id;
```

当前证据表没有单独保存 fee asset，因此验证器仅接受以 `USDT` 结尾的交易对，将 `fee` 解释为 USDT quote fee；其他报价资产一律拒绝，不能从 symbol 猜测非 USDT 的手续费单位。若未来支持其他结算资产，必须先扩展证据schema显式记录并验证费用资产。两个 LEFT JOIN 是刻意的：缺失订单或 intent 的证据行必须进入拒绝计数，不能被 INNER JOIN 静默过滤。intent payload/hash/schema/type 和订单原始数量也必须按查询字段完整传入。

## 准入规则

- 必须匹配 evidence 与 intent schema version 1；缺少费用、成交时间、订单/账户归属或 intent join 的记录拒绝。
- 核对成交事件与订单的绑定、成交时间与不可变事件时间一致；重新计算 intent payload SHA-256，并核对 intent 类型、交易对、方向、原始订单数量与订单表一致；证据内的决策上下文必须与不可变 intent 中的对应字段一致。
- 必须有正数成交量、成交价、arrival mid；费用、spread、盘口深度和盘口年龄必须是有限且非负数。
- 决策时间单位必须为秒，盘口快照时间单位必须为毫秒；成交时间按数据库现有秒单位解释。
- 决策时间不能晚于成交时间；盘口快照时间与记录的盘口年龄必须在 2ms 容差内一致。
- 必须同时存在真实记录的 market regime 与 regime version。缺失值不补齐、不推断、不回填。
- regime 版本会并入校准器使用的 `regime` 分组键（`label@version`），避免不同分类器版本混合；原始 label/version 也分别保留。由于下游校准器将分组键限制为 80 个字符，组合键超长时会以 `calibration_regime_key_too_long` 拒绝，不截断、不合并版本。
- 重复 `event_id` 会被拒绝。同一 symbol/regime-version/side 分组内若多个不同成交共享同一毫秒时间戳，由于当前证据 schema 没有可信的亚毫秒事件序列键、下游校准器又要求时间戳严格递增，验证器会将**整个冲突时间桶**标记为 `timestamp_collision_bucket` 并全部排除；不会按输入顺序或 event_id 任意保留一笔。该策略可能降低可用覆盖率，但不会把合法同毫秒成交误当作重复成交，也不会制造不可靠的先后顺序。
- 当前 `register_close_order` 写入的 CLOSE intent 尚未持久化决策时间、arrival mid、regime/version 和盘口快照上下文。因此这类平仓成交会明确计入 `close_context_missing` 并拒绝校准；当前样本范围仅包含上下文完整的成交，覆盖率对开/平仓方向存在结构性偏差，不能将 CLOSE 缺失视为随机缺失，也不能据此推断平仓成交成本。要纳入 CLOSE，必须先单独扩展并验证不可变 intent/evidence schema 与采集路径。
- 验证失败逐行拒绝并统计稳定的拒绝原因；不丢弃原始数据库记录。`rejected_rows` 含 event_id，`calibration_samples` 含逐笔成交字段，两者均属于账户级原始证据处理输出，只能留在现有 Paper DB owner 的本地离线环境；不得上传、发布或交给 research service。任何跨服务展示只能另行实现经过审查的 allowlisted 聚合报告。空查询返回 0/0 计数，不调用要求非空输入的校准器。

## 调用约定

调用方将上述 SQL 的行转换为字典列表，调用 `validate_paper_fill_evidence_rows(rows)`。只有返回的 `calibration_samples` 可以传给滑点评估器。报告会给出 source/accepted/rejected 数量、拒绝原因，并明确 `raw_evidence_modified=false`、`parameter_updates_applied=false`、`trading_authorized=false`。

验证器只检查记录内部的一致性，不会证明 PaperTrader 模拟成交等于真实市场成交。仍需使用独立公开 aggTrade 与订单簿回放进行交叉验证；在完成独立样本外验证前，流动性等级保持 `unrated`。
