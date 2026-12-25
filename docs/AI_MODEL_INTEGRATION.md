# AI 模型接入（第一阶段）

## 当前范围

本阶段新增受限的 OpenAI Responses API 文本适配器，供后续研究 worker 调用。它不是把 ChatGPT 对话本身搬到服务器，也不构成持续运行的研究代理。

- 默认关闭：AI_ENABLED=false、AI_PROVIDER=disabled。
- 显式启用时要求所选供应商对应的 API Key 与模型名。
- 支持 OpenAI、DeepSeek、Kimi 三种受限文本provider；可配置一个主模型、一个故障备用模型，以及一个独立的低频影子审查模型。备用只在主模型超时、网络错误、HTTP 429/5xx 时切换；影子模型不参与故障切换，不影响主模型结果。鉴权、参数、权限及其他 4xx 错误不切换，避免掩盖配置错误。
- DeepSeek 使用官方固定端点 `https://api.deepseek.com/chat/completions`，模型名通过配置指定（默认 `deepseek-flash`）；不接受自定义 API URL。
- API Key 仅从服务器环境变量/密钥管理器读取；不得提交到 Git、前端构建变量、日志或聊天。
- 固定请求官方 https://api.openai.com/v1/responses，不支持自定义 URL，避免把密钥发送到任意主机。
- 请求不提供 tools/function calling，不赋予交易、文件系统、shell、网络浏览或账户操作能力。
- 每次请求 store=false，限制输入字符、输出 token 和超时；不自动重试，避免重复计费。
- 错误不回显服务端响应正文；返回内容标记 research_only=true、trading_authorized=false、automatic_strategy_update=false。
- 此模块目前不接入策略执行器，不创建订单，不更改策略，不连接 Binance 私有 API。

## 配置

    AI_ENABLED=false
    AI_PROVIDER=disabled
    AI_PRIMARY_PROVIDER=openai
    AI_FALLBACK_PROVIDER=deepseek
    OPENAI_API_KEY=
    OPENAI_MODEL=
    DEEPSEEK_API_KEY=
    DEEPSEEK_MODEL=deepseek-flash
    AI_TIMEOUT_SECONDS=20
    AI_MAX_OUTPUT_TOKENS=1200
    AI_MAX_INPUT_CHARACTERS=20000

只有在确认账户、服务所在地及实际使用者均符合供应商官方服务地区政策后，才可以由管理员显式启用。服务器位于某个支持地区，并不能自动改变实际使用者的地区资格；不得使用 VPN、代理或虚假地址规避限制。

## 代码调用

    from backend.ai.provider import OpenAIResearchProvider

    provider = OpenAIResearchProvider.from_env()
    if provider is not None:
        report = provider.analyze("只提供脱敏后的研究证据。")

仓库现已提供OpenAI、DeepSeek和Kimi三个受限provider，SQLite持久化研究任务队列、输入白名单脱敏、费用预算账本和一次性研究worker。worker只接受重新验证过的安全提示；调用前为主备模型预留最大token预算，按实际usage结算，主模型失败usage未知时按最大预留保守记账。已提供systemd oneshot服务和10分钟timer模板，但timer默认不启用。当前仍缺少任务生产者/API、速率限制、人工审批UI、告警与账单核对；未配置费率/预算时worker拒绝调用。

## Kimi 官方接口依据\n\nKimi API 官方快速开始文档列出 OpenAI 兼容 Chat Completions 接口，国际平台端点为 `https://api.moonshot.ai/v1/chat/completions`，示例模型为 `kimi-k3.1-pro`。本项目固定使用该国际端点，不接受自定义host；只在管理员已核实平台账户、密钥、实际使用者地区资格及条款后显式启用。国际平台密钥与其他区域平台密钥不能混用，不能通过VPN、代理或虚假地址规避地区限制。当前K3.1 Pro官方价格页列示输入2美元/百万tokens、输出10美元/百万tokens，缓存写入和缓存命中另计；价格可能变化，worker必须由管理员显式提供当前费率。\n\n官方依据：\n- https://platform.kimi.ai/docs/get-your-api-key\n- https://platform.kimi.ai/docs/pricing/chat\n\n## DeepSeek 官方接口依据

DeepSeek 官方文档说明其 API 兼容 OpenAI Chat Completions 格式，官方 Base URL 为 `https://api.deepseek.com`，Chat Completions 路径为 `/chat/completions`。当前适配器使用固定完整端点，不允许通过环境变量改写主机地址。模型 ID 和价格可能更新，部署前应以官方文档和价格页为准：

- https://api-docs.deepseek.com/zh-cn/quick_start/your_first_api_call/
- https://api-docs.deepseek.com/api/create-chat-completion/

## 后续阶段

1. 供应商资格与数据处理评估。
2. 多供应商抽象和可配置模型路由。
3. 将持久化研究任务队列和费用预算账本接入受控worker，补齐调度、速率限制、审计与告警。
4. 研究数据最小化、脱敏及 prompt injection 防护。
5. 只读研究工具白名单；不授予交易/账户/密钥权限。
6. 候选策略和代码隔离沙箱、自动测试与样本外回测。
7. 人工审批、版本化发布与回滚。
8. 集中安全审查与故障注入测试。

## 已实现但尚未接线的基础组件

- `backend/ai/task_queue.py`：持久化任务、幂等键、并发领取、worker租约、过期回收、有限重试；结果必须显式标记仅研究且无交易授权。
- `backend/ai/usage_budget.py`：以USD微美元整数记账，按UTC自然月锁定预算上限；请求前按输入/输出token预留，完成后按真实usage结算，取消可释放预留。费率必须由部署管理员按供应商当期价格明确配置，不提供猜测默认值。
- 预算预留按保守的最大输入/输出token数执行。供应商实际usage若高于预留，账本会记录真实超额，但外部供应商计费本身无法由本地代码绝对封顶；应使用请求token上限并监控余额。

API 定价随模型变化，部署时必须以供应商当期官方价格为准；不要将估算费用写成固定套餐价格。


## 研究输入脱敏与worker边界

- `backend/ai/sanitizer.py` 只允许白名单市场字段（K线、指标、盘口摘要、资金费率、聚合成交和形态证据等）；账户余额、订单、钱包、API凭据等未知字段默认丢弃。
- 对自由文本中的Bearer/API secret/JWT/私钥/疑似密钥、邮箱和电话号码进行脱敏；过滤常见中英文提示注入语句；限制字符串、数组、嵌套深度和总payload字节数。
- `build_safe_research_prompt` 将筛选后的JSON证据放在明确的不可信数据边界内。
- 这属于纵深防御而非完美检测：不能保证识别所有秘密格式或提示注入。生产worker仍须只从受控数据结构构建prompt，禁止把原始用户文本、日志、账户数据或外部网页指令直接拼接进模型上下文。
- 研究worker已在模型调用前重新解析并校验提示词结构，拒绝被篡改或未脱敏的队列任务。底层provider仍是通用文本适配器，其他代码路径若绕过worker直接调用provider，仍可能发送未经脱敏的内容。


## 定时worker配置

worker每次systemd激活最多处理 `AI_WORKER_MAX_TASKS_PER_RUN` 个任务，默认3；timer每10分钟触发一次，模板默认不启用。必须先由应用的受控任务生产者调用 `ResearchTaskQueue.enqueue_research(question, evidence, task_id=...)` 写入结构化市场证据任务。当前仓库尚未提供面向前端的任务提交API。

启用前必须：
1. 核实模型供应商对实际使用者和账户所在地的服务资格与数据条款。
2. 在服务器密钥环境文件配置 `AI_ENABLED=true`、供应商API Key/模型、月度预算及当期官方输入/输出token价格；不得使用猜测费率。
3. 建立专用系统用户并确保只有该用户能读AI环境文件和数据库。
4. 先手动运行一次性worker并检查审计结果，再由管理员决定是否启用systemd timer。

`AI_ENABLED=false`、缺少预算、缺少任何已启用主备模型费率、或任务提示未通过白名单验证时均fail-closed。不要因为安装了timer就认为AI已启用。


## 主模型选择、预算与延迟

### 主模型

项目默认建议由 OpenAI API 主模型承担研究判断，DeepSeek 仅作故障备用。当前官方 API 定价页列出的 GPT-6 Sol 标准价格为每百万输入 tokens 2 美元、每百万输出 tokens 10 美元；它是可通过 API 调用的 OpenAI 模型，不等于当前 ChatGPT App 对话会话本身，也不保证与 ChatGPT 产品内所选模型完全相同。部署前应再次核对模型可用性、账号资格和价格：https://developers.openai.com/api/docs/pricing 。

建议首期配置 OPENAI_MODEL=gpt-6-sol，DeepSeek Flash 官方当前定价与模型版本见 https://api-docs.deepseek.com/quick_start/pricing/ 。

### 月度总预算：目标250–260元，绝对上限280元人民币

按总支出而非单看模型API费用控制。当前可执行的预算基准为：

| 项目 | 月度额度（人民币） |
|---|---:|
| VPS（尚未购买） | 90元目标；最多100元 |
| OpenAI API | 115元目标；最多120元 |
| DeepSeek API | 8元目标；最多10元 |
| Kimi API | 12元候选预留；最多15元，当前尚未接入 |
| 汇率、网络、监控及意外预留 | 35元 |
| **目标合计** | **260元** |
| **绝对上限组合** | **280元** |

绝对上限组合按 VPS 100 + OpenAI 120 + DeepSeek 10 + Kimi 15 + 预留 35 = 280 元计算。目标组合按 90 + 115 + 8 + 12 + 35 = 260 元计算。VPS尚未购买；不得自动下单。Kimi额度只是预算预留，不代表仓库已接入Kimi或供应商资格、模型价格已核实。

当前worker的 `AI_MONTHLY_BUDGET_USD` 是OpenAI/DeepSeek/Kimi等已配置provider共用的USD费用账本上限，不是人民币总预算，也不含VPS。部署时应根据当月汇率和支付费用，将可用AI API额度折算为USD并留出缓冲；不得简单把人民币总预算全部填入该变量。建议初始把当前已接入的OpenAI、DeepSeek与可选Kimi API合计硬上限设在约18 USD/月，只有核实实际汇率、Kimi是否接入及总预算余量后，才允许人工调整。预算不足时降低调用频率或停止调用，不自动提高上限。

模型价格、汇率、税费、缓存计价和地区资格均可能变化，部署前必须核验供应商官方页面和实际账户账单。供应商账单仍需与本地token账本定期核对。

### 延迟测量口径

- 行情延迟：用交易所事件时间与服务器收到消息的UTC墙钟时间差计算；另记录本地单调时钟用于进程内耗时。必须监测服务器NTP/时钟偏差，否则负延迟不能被误判为极速行情。
- AI延迟：使用单调时钟测量从发起API请求到收到完整响应的时间，按provider/model分别统计p50、p95、p99、超时率和故障切换耗时。
- 新增 backend/market_data/latency_metrics.py 提供有界样本、分位数和时钟偏差统计；OpenAI/DeepSeek响应也返回 latency_ms。该指标尚未接入生产仪表盘，真实网络实测尚未发生。

Binance现货差分深度WebSocket可选100ms或1000ms更新；这只是交易所推送频率，不等于服务器端到端延迟。USD-M Futures公共深度流需使用官方 /public 路由；连接有24小时生命周期，必须处理计划重连和断线期间的本地订单簿重新同步。参考官方文档：
- https://developers.binance.info/en/docs/catalog/core-trading-spot-trading/api/ws-streams/~
- https://developers.binance.me/en/docs/products/derivatives-trading-usds-futures/websocket-market-streams/Connect

未购买服务器、未从目标网络做连续实测前，不能宣称已有固定延迟。首轮容量规划暂以行情事件到达服务器约0.1–1秒、普通短上下文AI完整响应约1–5秒作为待验证目标区间；复杂推理、网络拥塞、限流或备用切换可能达到数秒至20秒超时。它们是工程预算值，不是Binance/OpenAI承诺或当前实测数据。部署后至少采集24小时并报告p50/p95/p99、丢包/重连、时钟偏差和模型超时率，再决定策略节奏。

### 决策架构

1. Binance WebSocket持续接收成交、盘口和标记价；本地程序负责订单簿同步、指标计算、行情新鲜度和硬风控，不能等待LLM处理每条tick。
2. 在K线收盘、结构突破/失效、异常成交/资金费率变化、风险状态改变等关键节点，将最小化、脱敏后的结构化证据入队，由OpenAI主模型分析；DeepSeek只在可重试故障时接管。
3. AI输出方向倾向、置信度、依据、反证、无效条件和建议观察期限，均为非约束研究意见；策略状态机与统一风控独立验证，风险层可无条件否决。
4. 如果AI超时、行情过期、盘口失同步、证据不足或成本预算不足，保持观望/拒绝新开仓；不能用旧AI结论冒充实时判断。
5. 初期只生成研究报告与影子信号，不因AI建议自动进入模拟执行；人工审核、两年真实数据验证和全策略统一账本验收完成前不开放。
\n\n### 三模型低频影子交叉审查

路由现在支持三种互相独立的角色：
- 主模型：负责常规研究任务。
- 备用模型：仅在主模型遇到可重试的瞬时故障时接管。
- 影子审查模型：可通过 `AI_SHADOW_PROVIDER` 显式配置，必须与主模型、备用模型不同；按稳定任务ID抽样，默认每10个任务最多审查1个，不逐tick调用。

影子模型只独立分析同一份已脱敏证据，不接收主模型输出作为指令，不投票、不合并成交易信号，也不改变主模型结果。结果附加到研究任务审计记录，固定标记 `research_only=true`、`trading_authorized=false`、`decision_authorized=false`。影子审查失败或预算不足不会阻断已完成的主研究结果，也不会触发交易动作。

主、备和影子模型共用同一个 `AI_MONTHLY_BUDGET_USD` 费用账本；影子模型调用前独立预留预算，成功后按实际usage结算，异常时按最大预留保守结算。缺少费率、预算不足或提示未通过白名单验证时不调用。部署配置示例：

    AI_PRIMARY_PROVIDER=openai
    AI_FALLBACK_PROVIDER=deepseek
    AI_SHADOW_PROVIDER=kimi
    AI_SHADOW_REVIEW_EVERY_N=10

三种模型的费率都必须由管理员按供应商当前官方价格配置。该能力是低频独立研究审查，不是统计意义上的模型准确率保证，也不代表已经完成模型分歧校准。\n

## 延迟监控接线状态

研究worker现可注入 `LatencyMetrics`，按最终响应provider/model记录从主备链调用开始到完整响应结束的总耗时；故障切换记录在实际提供结果的备用provider下，状态标记为 `fallback`。worker CLI会把本次运行的AI延迟摘要写入标准输出，包含p50/p95/p99与状态计数。

这只是AI worker级的进程内观测：单次oneshot进程退出后样本不会自动跨进程累计。行情事件到达延迟仍未接入所有WebSocket/REST入口，生产仪表盘、持久化聚合、NTP偏差和目标服务器24小时网络实测仍未完成。不能把当前指标接线描述为全链路延迟监控已验收。
