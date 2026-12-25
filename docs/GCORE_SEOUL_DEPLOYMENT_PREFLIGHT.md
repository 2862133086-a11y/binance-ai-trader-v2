# Gcore Seoul VPS 部署前检查

> 检查日期：2026-12-25  
> 目标：Gcore 韩国首尔 VPS，预算约 15–20 USD/月；暂不购买、不部署、不产生费用。  
> 项目约束：Paper Only、统一模拟本金 200 USDT、不连接真实账户私有接口、不申请交易权限 API Key、不提交真实订单。

## 1. Gcore 套餐核对

Gcore 的 Seoul VPS 页面列出以下两种 4 vCPU / 4 GB 方案：

| 套餐 | CPU / RAM | 磁盘 | 网络 | 页面显示价格 |
|---|---:|---:|---:|---:|
| KVM-HIGHCPU-SSD-1-KX | 4 vCPU / 4 GB | 100 GB SSD | 100 Mbps / 1,000 GB流量 | 首月促销 €7.50；页面显示常规月价 €14.99 |
| KVM-SSD-3-KX | 4 vCPU / 4 GB | 50 GB SSD | 50 Mbps / 500 GB流量 | 首月促销 €7.50；页面显示常规月价 €14.99 |

价格页面注明数据截至 2026-12-24，最终以订单页金额为准。促销价不能当作长期续费价。当前预算下，优先进一步核对 KVM-HIGHCPU-SSD-1-KX 的常规续费金额、税费、付款周期、退款规则、可用镜像和是否能分配稳定公网 IPv4。

注意：Gcore Cloud 的虚拟机产品与 Gcore Hosting 的 KVM VPS 是不同产品线，不能混用价格或套餐规格。本项目本轮评估的是 Seoul Hosting VPS 页面列出的 KVM 套餐。

## 2. 仓库部署资产检查

### 已有能力

- 根目录存在 Python 3.12 Dockerfile；容器使用非 root 用户 10001，安装依赖后卸载 pip/setuptools，并设置只读运行文件系统的 Compose 示例。
- 已有 systemd 模板：Paper Runtime、Paper API、K线归档、aggTrade归档、资金费历史归档/研究、数据保留和 TradFi 目录刷新等。
- 已有 Linux 部署说明，包含非 root 服务账户、环境文件权限、SQLite StateDirectory、账户租约、共享归档活动锁、Nginx TLS 反向代理。
- FastAPI 默认监听 127.0.0.1；部署说明要求远程访问必须经 TLS 反向代理，不得直接暴露 8000 端口。
- 前端已有生产构建说明及 PWA；浏览器凭证只保留在页面内存，不应放入 Vite 构建变量。
- .env.example 默认 TRADING_MODE=paper、LIVE_TRADING_ENABLED=false、PAPER_RUNTIME_ENABLED=false、PAPER_RUNTIME_EXECUTE=false；不需要也不应配置 Binance 私有交易凭证。

### 部署缺口与注意事项

1. 根目录 docker-compose.yml 当前只启动 backend.strategy.altcoin_monitor，不能代表完整交易系统的生产 Compose 编排。
2. 根目录 Dockerfile 只复制 backend，不构建或托管 React 前端。现有生产方案是 systemd 运行后端、Nginx 单独托管 frontend/dist，需要按 deploy/README.md 实施。
3. Paper API systemd 单元会在同一进程内启动 PaperTradingRuntime；不要同时启用 binance-paper-runtime.service 和 binance-paper-api.service，否则账户租约冲突是预期的 fail-closed 行为。
4. .env.example 中策略执行默认关闭。部署初期只能以行情观察/影子模式启动；在统一账本全策略原子接入和风险门禁验收前，不得设置 PAPER_RUNTIME_EXECUTE=true。
5. TASKS.md 明确普通策略、资金费率套利与统一现金账本仍存在独立状态路径；统一账本部署编排、旧 schema 迁移、其他开仓入口门禁尚未全部完成。当前统一账本 readiness 应保持 fail-closed，不能将“服务启动成功”误认为允许模拟开仓。
6. 现有 Docker Compose 没有完整服务资源编排；4 GB RAM 不能未经压测就同时承载所有归档、研究、回测、API 和前端构建任务。首期应限制为少量常驻服务，将构建/大型回测放到外部 CI 或临时任务环境，并实测内存峰值、磁盘增长和 OOM 风险。
7. Nginx 配置已有 TLS、CSP、HSTS、Host/API 反向代理和基础限流示例；仍需实际域名、证书、可信来源、管理员/只读密钥轮换及外网访问策略。不得把 8000 端口直接开放公网。
8. 当前 AI 复盘模块 backend/trading/ai_review_report.py 是基于交易记录生成证据、分组和候选实验的确定性报告，不是已接入外部大语言模型的自主研究代理。仓库环境模板未发现 OpenAI/DeepSeek 等模型 API 配置项；模型供应商适配、费用预算、数据脱敏、工具权限隔离、候选代码沙箱和人工批准工作流仍需单独开发与验收。
9. 当前仓库没有证明已在 Gcore 首尔或中国大陆运营商网络上完成连通性测试。购买前必须先确认试用/退款政策或可验证测试 IP；实际测试大陆电信/联通/移动晚高峰延迟、丢包、路由、Binance 公共 REST 与 WebSocket 长连接及自动重连。不能仅以地理距离推断网络稳定。
10. 历史市场数据只保留最近两年，但订单、账户资金流水和审计证据不按两年规则删除。100 GB 磁盘是否足够，需先限定首期交易对、周期和归档数据类型，并实测增长；不能在未知全量 aggTrade 采集量时承诺容量足够。

## 3. 首期建议运行范围

4 vCPU / 4 GB / 100 GB 可以作为低成本影子观察环境的候选配置，但不是全功能生产部署规格。建议先只运行：
- Paper API + Paper Runtime（策略执行保持关闭，只做状态/行情观察，且只启动一个持有账户租约的实例）；
- 必要的公开行情健康检查；
- Nginx 静态前端与 HTTPS；
- 受控备份、日志轮转和资源监控。

研究回测、前端构建、两年历史数据批量回补和其他高峰值任务放到 CI 或临时任务环境。未完成统一账本与故障注入验收前，不开放模拟自动开仓。

## 4. 购买前验收清单

- [ ] Gcore 确认 Seoul KVM-HIGHCPU-SSD-1-KX 的常规续费、税费、付款周期、退款和 IPv4 条件。
- [ ] 获得可从用户实际大陆网络测试的 IP/试用环境；测量电信、联通、移动晚高峰延迟、丢包和路由。
- [ ] Binance 公开 REST 与 WebSocket 至少连续 24 小时测试，验证断线重连、时间戳和数据缺口恢复。
- [ ] 在 4 GB 约束下完成服务组合压测、内存峰值、磁盘增长、日志轮转和 OOM 保护验证。
- [ ] 验证 systemd 单实例账户租约、服务重启、SQLite 备份恢复和权限隔离。
- [ ] 完成统一账本全策略接入、旧 schema 迁移、开仓 fail-closed 门禁和并发/断线/崩溃故障注入。
- [ ] 完成 TLS、Host 白名单、API 密钥分角色、密钥轮换、Nginx 限流、备份加密和管理面板外网访问控制。
- [ ] AI 模型供应商与部署地/用户所在地使用资格、隐私与跨境数据规则、API 预算限制和模型工具权限完成审核。
- [ ] AI 候选策略/代码只能进入隔离沙箱；测试、回测、样本外验证和人工审批全部通过后才允许发布到模拟环境。

## 5. 本轮结论

**状态：有条件可用于后续影子观察，不具备直接启动自动模拟交易的部署许可。**

Gcore Seoul KVM-HIGHCPU-SSD-1-KX 的页面规格与预算初步匹配，但网络、续费总价、4 GB 资源容量和用户所在地服务可用性尚未实测。仓库已有 systemd/Nginx 部署基础，但 Compose 示例不是完整生产编排。统一账本全策略接入和自主 LLM 研究服务仍是明确阻塞项。

本轮没有购买服务器、没有部署、没有启动交易，也没有更改任何实盘权限。