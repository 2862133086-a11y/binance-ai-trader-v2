# AI 模型接入（第一阶段）

## 当前范围

本阶段新增受限的 OpenAI Responses API 文本适配器，供后续研究 worker 调用。它不是把 ChatGPT 对话本身搬到服务器，也不构成持续运行的研究代理。

- 默认关闭：AI_ENABLED=false、AI_PROVIDER=disabled。
- 显式启用时要求 OPENAI_API_KEY 与 OPENAI_MODEL。
- API Key 仅从服务器环境变量/密钥管理器读取；不得提交到 Git、前端构建变量、日志或聊天。
- 固定请求官方 https://api.openai.com/v1/responses，不支持自定义 URL，避免把密钥发送到任意主机。
- 请求不提供 tools/function calling，不赋予交易、文件系统、shell、网络浏览或账户操作能力。
- 每次请求 store=false，限制输入字符、输出 token 和超时；不自动重试，避免重复计费。
- 错误不回显服务端响应正文；返回内容标记 research_only=true、trading_authorized=false、automatic_strategy_update=false。
- 此模块目前不接入策略执行器，不创建订单，不更改策略，不连接 Binance 私有 API。

## 配置

    AI_ENABLED=false
    AI_PROVIDER=disabled
    OPENAI_API_KEY=
    OPENAI_MODEL=
    AI_TIMEOUT_SECONDS=20
    AI_MAX_OUTPUT_TOKENS=1200
    AI_MAX_INPUT_CHARACTERS=20000

只有在确认账户、服务所在地及实际使用者均符合供应商官方服务地区政策后，才可以由管理员显式启用。服务器位于某个支持地区，并不能自动改变实际使用者的地区资格；不得使用 VPN、代理或虚假地址规避限制。

## 代码调用

    from backend.ai.provider import OpenAIResearchProvider

    provider = OpenAIResearchProvider.from_env()
    if provider is not None:
        report = provider.analyze("只提供脱敏后的研究证据。")

生产调用者还必须实现任务队列、调用频率/费用预算、审计日志、敏感数据脱敏、用户权限隔离、人工审批和失败退避。当前阶段尚未实现这些生产运行组件，因此不得将此适配器直接当作 24/7 AI worker。

## 后续阶段

1. 供应商资格与数据处理评估。
2. 多供应商抽象和可配置模型路由。
3. 持久化研究任务队列、幂等任务、速率/费用预算与审计。
4. 研究数据最小化、脱敏及 prompt injection 防护。
5. 只读研究工具白名单；不授予交易/账户/密钥权限。
6. 候选策略和代码隔离沙箱、自动测试与样本外回测。
7. 人工审批、版本化发布与回滚。
8. 集中安全审查与故障注入测试。

API 定价随模型变化，部署时必须以供应商当期官方价格为准；不要将估算费用写成固定套餐价格。
