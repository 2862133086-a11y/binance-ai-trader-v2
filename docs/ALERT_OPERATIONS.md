# 告警运行与故障处理手册

## 1. 当前能力与边界

系统已有有界告警分发器、冷却去重、行情质量/陈旧行情告警、模拟账户风险告警、模拟订单执行异常告警，以及SQLite持久化审计sink。

- 所有通知均由调用方显式触发；普通状态查询不发送通知。
- SQLite审计日志默认只记录，不会自动配置外部推送。
- 只有显式传入 `notifier` 回调时才会调用外部通知实现。
- 这是模拟交易告警，不会连接交易所私有API，不会创建、撤销或平仓订单。
- 告警投递状态 `delivered` 仅表示注入的回调正常返回，不代表第三方客户端已阅读或确认。
- 分发器冷却状态是进程内存状态；进程重启后会重置。审计日志持久化，但当前不提供跨重启的自动补发队列或 exactly-once 保证。


## 2.1 告警管理API的操作员凭据

告警查询使用独立的 `PAPER_API_KEY`；告警确认、解决和失败重试必须使用逐人独立的操作员Bearer凭据。应用创建时通过 `operator_keys` 注入操作员ID到密钥的映射：

```python
import os
from backend.api.app import create_app

app = create_app(
    service=paper_trading_service,
    api_key=os.environ["PAPER_API_KEY"],
    admin_key=os.environ["PAPER_ADMIN_KEY"],
    operator_keys={
        "ops.alice": os.environ["PAPER_OPERATOR_ALICE_KEY"],
        "ops.bob": os.environ["PAPER_OPERATOR_BOB_KEY"],
    },
    alert_audit_log=audit,
)
```

- 每位操作员使用不同的高熵密钥，至少24个字符；不得与读取密钥、管理员密钥或其他操作员密钥复用。
- 操作员ID由服务端根据已验证的Bearer密钥映射得出；告警管理API不再信任客户端提交的 `X-Operator-ID`。
- 未配置 `operator_keys` 时，告警确认、解决和重试接口返回503并拒绝操作；共享管理员密钥不能替代个人操作员凭据。
- 凭据应通过部署平台Secret管理注入，严禁写入代码仓库、日志或告警details；人员离岗时应撤销对应密钥。
- 告警确认/解决及重试记录均持久化服务端识别出的操作员ID。管理员密钥仍用于其他管理控制接口，不应与个人操作员凭据混用。

## 3. 显式配置方式

将SQLite审计sink注入告警分发器。数据库路径必须位于持久化、可写的数据卷中；不要放在只读容器根文件系统中。

```python
from backend.market_data.alert_audit_log import SQLiteAlertAuditLog
from backend.market_data.alert_dispatcher import MarketAlertDispatcher

audit = SQLiteAlertAuditLog(
    "/app/data/alert_audit.sqlite3",
    # 可选：传入由部署方维护的通知回调。
    # notifier=your_notification_callback,
    max_rows=100_000,
)
dispatcher = MarketAlertDispatcher(
    audit,
    cooldown_seconds=300,
    max_entries=10_000,
)

# 在应用显式触发告警的路径调用：
dispatcher.dispatch({
    "category": "operations_check",
    "severity": "warning",
    "symbol": "BTCUSDT",
    "message": "示例运行告警",
    "details": {"source": "manual_check"},
})
```

未设置 `notifier` 时，事件状态为 `recorded`，代表已写入本地SQLite，不代表外部已通知。接入真实通知服务前，必须先验证凭据管理、网络超时、限流、隐私和失败策略；不要把token、API key、密码或个人信息写入details。

## 4. 查询审计记录

```python
from backend.market_data.alert_audit_log import SQLiteAlertAuditLog

audit = SQLiteAlertAuditLog("/app/data/alert_audit.sqlite3")
print(audit.status())
print(audit.list_events(limit=100))
print(audit.list_events(delivery_status="failed", limit=100))
print(audit.list_events(category="paper_order_stale", limit=100))
```

状态含义：

| 状态 | 含义 | 处理 |
| --- | --- | --- |
| `recorded` | 事件已持久化，未配置外部通知回调 | 若需要外部通知，检查部署配置 |
| `delivered` | 注入的通知回调正常返回 | 仍应检查通知平台侧投递/送达状态 |
| `failed` | 通知回调抛出异常，失败原因已写入 | 检查网络、凭据、限流和服务状态，再显式重试 |

## 5. 故障处理流程

### 通知失败

1. 查询 `delivery_status="failed"` 的记录，记录event_id、category、fingerprint和错误摘要。
2. 检查通知回调依赖的网络连通性、凭据有效期、目标地址、服务限流和超时配置。
3. 先用非交易类测试事件验证通知通道。
4. 修复原因后，可使用 `audit.retry_failed(event_id)` 显式重试失败记录；该操作会创建新的审计尝试，原始失败记录保留。也可通过应用的显式告警入口重新分发原事件；不要直接修改或删除审计记录。
5. 确认新投递记录状态为 `delivered`，并在外部通知服务可用时核对平台侧结果。

当前实现不会自动重试失败事件。手动重新分发会生成新的审计尝试记录。外部服务可能在回调抛错前已接收请求，因此重试存在重复通知可能；通知回调应尽可能使用fingerprint实现幂等。


单条失败记录的显式重试示例：

```python
from backend.market_data.alert_audit_log import SQLiteAlertAuditLog

audit = SQLiteAlertAuditLog(
    "/app/data/alert_audit.sqlite3",
    notifier=your_notification_callback,
)
result = audit.retry_failed(event_id=123)
print(result)
```

该接口只允许重试当前仍保留且状态为 `failed` 的事件，并要求已配置通知回调。每次重试都会新增审计行，原始失败行不会被覆盖。当前没有后台自动重试worker；运维人员应先排查失败原因，再显式调用。并发运维人员应避免同时重试同一事件，以免造成重复通知。

### SQLite不可写、磁盘满或数据库损坏

1. 不要通过关闭风控或绕过告警来恢复服务。
2. 检查数据卷挂载、目录权限、剩余空间、文件系统只读状态和SQLite错误。
3. 在停止写入或确保一致性后，备份数据库文件；启用WAL时应使用SQLite一致性备份方式，不要只复制主数据库文件而忽略WAL状态。
4. 在副本上执行完整性检查与恢复演练，确认后再切换。
5. 修复后发送测试告警并确认审计记录可读取。

审计写入失败时sink会向调用方抛错，分发器不会把该事件标记为已发送；应由上层监控捕获并告警。不要让审计sink异常阻断或修改交易风控状态。

### 告警重复或短时间未再次出现

- 检查分发器冷却时间及事件fingerprint。相同规范化事件在冷却期内会被抑制。
- 冷却记录仅存在于当前进程内，重启后可能再次发送。
- 不要为了消除重复而删除审计证据；应先确认是否为相同事件、状态是否恢复，以及通知平台是否重复投递。

### 严重模拟账户风险或订单异常

- 账户破产、连续亏损/每日亏损熔断、人工暂停、订单拒绝/过期、长时间未完成等告警只用于提示。
- 先查看模拟账户快照、账户暂停状态、订单状态和恢复/对账报告。
- 不要因告警通知成功就认为订单已成交、撤单已完成或账户风险已解除。
- 不要自动重试下单、自动反手或擅自解除暂停；按照已有模拟账户恢复流程核验。


## 6. 人工确认与解决记录

SQLite审计日志支持追加式人工复核记录：

```python
from backend.market_data.alert_audit_log import SQLiteAlertAuditLog

audit = SQLiteAlertAuditLog("/app/data/alert_audit.sqlite3")
audit.acknowledge(
    event_id=123,
    actor="ops.user",
    note="已检查模拟账户风险快照",
)
audit.resolve(
    event_id=123,
    actor="ops.user",
    note="已核实订单状态并完成模拟账户复核",
)
print(audit.review_status(123))
print(audit.list_reviews(123))\nprint(audit.list_retry_operations(123))
```

- 事件必须先被确认，才能标记为已解决；同一事件不允许重复确认。
- 每次确认/解决都会追加独立记录，包含actor、备注和时间戳，不覆盖原始告警。
- 记录仅代表人工复核流程状态，不代表交易所订单状态或账户风险已自动解除。
- 直接调用 `SQLiteAlertAuditLog` 的方法本身不执行身份认证；上层调用方必须先验证操作者身份和权限。FastAPI告警管理写接口已通过逐操作员Bearer凭据完成认证，并由服务端映射审计actor。
- 当原始告警因有界保留策略被清理时，其关联复核历史也会随之清理；重要事故需按组织审计策略归档备份。

## 7. 运维检查清单

- [ ] 数据库位于持久化可写卷，权限仅授予运行服务所需用户。
- [ ] 监控磁盘空间、SQLite写入错误和数据库可读性。
- [ ] 定期检查 `audit.status()` 和失败记录数量。
- [ ] 对审计数据库进行一致性备份并定期恢复演练。
- [ ] 外部通知回调使用安全的secret管理、有限超时和幂等键。
- [ ] 通知服务故障不会关闭、放宽或绕过交易风控。
- [ ] 保持模拟交易；在独立完成安全审核前，不启用真实账户和真实下单。

## 8. 尚未实现的运维能力

当前不包含自动补发worker、跨重启冷却状态持久化、外部通知平台送达回执、告警确认/升级机制、审计日志异地备份调度和在线仪表盘。上述能力需要独立设计、测试和验收，不能把当前SQLite记录能力误认为完整生产级告警平台。
