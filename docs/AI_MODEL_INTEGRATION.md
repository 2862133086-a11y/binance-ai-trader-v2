# AI 模型接入（第一阶段）

## 当前范围

本阶段新增受限的 OpenAI Responses API 文本适配器，供后续研究 worker 调用。它不是把 ChatGPT 对话本身搬到服务器，也不构成持续运行的研究代理。

- 默认关闭：AI_ENABLED=false、AI_PROVIDER=disabled。
- 显式启用时要求所选供应商对应的 API Key 与模型名。
- 支持 OpenAI 主模型 + DeepSeek 备用模型，或反向配置；备用只在主模型超时、网络错误、HTTP 429/5xx 时切换。鉴权、参数、权限及其他 4xx 错误不切换，避免掩盖配置错误。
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

仓库现已提供SQLite持久化研究任务队列（幂等入队、worker租约、过期回收、有限重试）和SQLite费用预算账本（调用前预留、按token usage结算、UTC月度预算锁定）。但它们尚未由后台worker串联到模型调用：没有worker调度器、没有自动费用预留/结算闭环，也没有完成脱敏、速率限制、审计告警和人工审批UI。当前仍不得将适配器或队列直接当作24/7 AI代理。

## DeepSeek 官方接口依据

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


## 研究输入脱敏基础组件（尚未接入worker）

- `backend/ai/sanitizer.py` 只允许白名单市场字段（K线、指标、盘口摘要、资金费率、聚合成交和形态证据等）；账户余额、订单、钱包、API凭据等未知字段默认丢弃。
- 对自由文本中的Bearer/API secret/JWT/私钥/疑似密钥、邮箱和电话号码进行脱敏；过滤常见中英文提示注入语句；限制字符串、数组、嵌套深度和总payload字节数。
- `build_safe_research_prompt` 将筛选后的JSON证据放在明确的不可信数据边界内。
- 这属于纵深防御而非完美检测：不能保证识别所有秘密格式或提示注入。生产worker仍须只从受控数据结构构建prompt，禁止把原始用户文本、日志、账户数据或外部网页指令直接拼接进模型上下文。
- 目前provider仍可被代码直接传入普通字符串；必须在worker接线时强制经过sanitizer，并增加端到端测试后才允许启用AI。
