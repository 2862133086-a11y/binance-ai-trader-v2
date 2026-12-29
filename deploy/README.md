# Linux模拟运行部署

## 运行模式选择

同一模拟账户同一时刻只能由一个PaperTradingRuntime持有账户租约。二选一：

- 仅后台模拟运行：`binance-paper-runtime.service`
- 后台模拟运行 + FastAPI控制面：`binance-paper-api.service`

**不要同时启用这两个unit。** 两者使用同一数据库和账户租约；同时启动时第二个实例应因租约冲突失败关闭。

## API控制面部署

生产API采用Owner Auth认证。浏览器通过同源HTTPS访问控制台，使用服务端HttpOnly会话Cookie和CSRF令牌；不得再按旧版“无登录/API Key”说明配置。

1. 按项目README准备Python虚拟环境、依赖和`binance-trader`非root系统用户。
2. 创建`/etc/binance-ai-trader/paper-runtime.env`，配置Paper运行参数及Host白名单。至少保持：

```bash
PAPER_RUNTIME_ENABLED=true
PAPER_RUNTIME_EXECUTE=false
TRADING_MODE=paper
LIVE_TRADING_ENABLED=false
PAPER_RUNTIME_SYMBOLS=BTCUSDT,ETHUSDT
PAPER_ACCOUNT_KEY=paper-main
API_ALLOWED_HOSTS=paperharbor.duckdns.org,localhost,127.0.0.1
API_HOST=127.0.0.1
API_PORT=8000
PAPER_API_RATE_LIMIT_REQUESTS=120
PAPER_API_RATE_LIMIT_WINDOW_SECONDS=60
PAPER_API_RATE_LIMIT_MAX_CLIENTS=10000
```

3. 单独创建`/etc/binance-ai-trader/auth.env`，只保存服务端认证配置，不得提交Git、写入前端构建产物或发送到聊天。配置项包括：
   - `AUTH_PASSWORD_HASH`：按`backend/api/AUTHENTICATION.md`规定的scrypt格式离线生成；不要把明文密码写入shell历史、命令参数或日志。
   - `AUTH_SESSION_SECRET`：至少32字节的密码学随机秘密。
   - `API_WRITE_ALLOWED_ORIGIN`：精确的HTTPS来源，例如本部署使用的`https://paperharbor.duckdns.org`。
   - `API_TRUSTED_PROXY_IPS`：仅填写实际直接连接API的可信代理IP；本机Caddy反代通常为`127.0.0.1,::1`。若代理拓扑不同，必须先核对实际连接地址，不能盲目照抄。
   - 可选`AUTH_SESSION_TTL_SECONDS`，默认28800秒，允许范围300–86400秒。

4. 两个环境文件均设置为`0640 root:binance-trader`，父目录为`0750 root:binance-trader`。不要把交易所私有API Key、实盘凭证或AI模型Key放入Paper API认证文件。验证环境变量时只输出存在性/校验结果，不打印值。
5. 安装`deploy/systemd/binance-paper-api.service`。该模板加载`paper-runtime.env`和独立的`auth.env`；认证文件缺失时服务应启动失败。先检查模板和文件权限，再按单独批准的变更计划执行systemd操作。
6. API只监听`127.0.0.1:8000`，不得暴露8000公网端口。Caddy必须在静态文件/SPA fallback之前，将`/api`、`/api/*`和`/healthz`反向代理到`127.0.0.1:8000`，并保留原始路径。不要为同源控制台开放宽泛CORS。
7. 生产Uvicorn固定单worker。会话与登录限流保存在进程内存，重启后所有会话失效；不得增加worker数，除非先将状态迁移到共享、原子存储。
8. 部署后先验证登录、会话查询、CSRF写请求、退出登录、401/403行为、`Cache-Control: no-store`和Caddy转发，再开放控制台访问。部署、服务重启和环境文件修改必须另行取得明确批准。

## API功能边界与状态说明

- Paper账户、订单、运行状态、暂停/恢复和紧急模拟平仓通过同源API提供；不提供真实交易下单路由。
- 告警审计SQLite库由API创建并可查询/复核；当前未配置通知投递器或告警重试worker，因此不能宣称外部通知投递/重试已启用。
- 统一现金账本目前仍是独立记账组件，尚未与普通策略成交、持仓和保证金状态实现同一事务原子集成。API对账接口会如实报告集成状态；不得把独立账本余额当作普通Paper账户的已同步余额，也不得绕过对账告警。
- 美股行情仅在同时配置有效的`ALPACA_API_KEY`和`ALPACA_SECRET_KEY`后启用；未配置时接口返回不可用，不会伪造报价。
- `PAPER_RUNTIME_EXECUTE=false`时只扫描行情和策略，不创建模拟订单。保持该设置用于首次上线观察；后续启用模拟执行必须单独验收。无论如何都不得启用实盘模式。

## 数据目录

systemd通过`StateDirectory=binance-ai-trader`提供`/var/lib/binance-ai-trader`可写目录。订单状态、统一现金账本、告警审计、策略注册表、研究队列、资金费研究历史和同步数据集均固定放在此本地持久化目录。服务启用`PAPER_REQUIRE_LOCAL_SQLITE_FILESYSTEM=true`和`PAPER_REQUIRE_ACCOUNT_LEASE=true`；SQLite数据库必须位于受支持的本地文件系统，且同一Paper账户只能由一个运行实例持有租约。

## 历史归档活动任务跨进程协调

历史清理、回测和研究必须共享同一个SQLite协调库，不能各自使用私有目录中的默认锁文件。代码默认读取环境变量`ARCHIVE_ACTIVITY_LOCK_DATABASE`；systemd模板统一指向：

`/var/lib/binance-archive-coordination/archive_activity.sqlite3`

在创建好`binance-market-archive`、`binance-funding-archive`、`binance-trader`和`binance-funding-research`服务账户后，以root运行一次：

```bash
sudo bash deploy/setup_archive_coordination.sh
```

脚本创建专用共享组和受限目录，将四个服务账户加入共享组，并设置协调数据库为组可读写。相关systemd模板已配置相同数据库路径、SupplementaryGroups和ReadWritePaths；执行后需要重新加载并重启相关服务：

```bash
sudo systemctl daemon-reload
sudo systemctl restart binance-market-data-retention.service
sudo systemctl restart binance-kline-archive.service
sudo systemctl restart binance-agg-trade-archive.service
sudo systemctl restart binance-funding-history-archive.service
sudo systemctl restart binance-funding-history-retention.service
sudo systemctl restart binance-borrow-history-retention.service
sudo systemctl restart binance-funding-research.service
sudo systemctl restart binance-paper-api.service
```

手动运行的回测/研究CLI也必须使用同一路径，例如设置`ARCHIVE_ACTIVITY_LOCK_DATABASE`环境变量。已接入的Walk-forward、同步资金费数据集构建、资金费套利回测信号构建、已存预测准确率评估、K线归档周期、资金费历史归档周期，以及实时aggTrade WebSocket单条消息写入、市场数据质量报告读取、Binance Vision月度K线/aggTrade导入，以及一次性资金费历史和K线归档CLI写入会自动登记活动租约。两个一次性CLI支持`--activity-lock-database`，默认读取共享协调数据库环境变量。归档服务只在每个有限周期/消息处理期间持有租约，不会在轮询间隔或WebSocket空闲期间长期占锁。若清理窗口先取得独占租约，K线/资金费归档周期返回blocked并在下一轮重试；实时aggTrade消息被拒绝并触发WebSocket重连。其他未接入入口不会自动受到保护，不能因为服务共享了数据库就认为所有任务已登记。SQLite租约只适用于单机本地文件系统，不可放在NFS/SMB等共享网络文件系统，也不是跨主机分布式锁。

## 前端与Caddy

1. 在项目目录执行`cd frontend && npm ci && npm run build`。
2. 将`frontend/dist`部署到Caddy可读取的`/opt/binance-ai-trader-v2/frontend/dist`约定目录。
3. 前端静态资源使用`/console/`基础路径，但API始终使用站点根路径`/api/...`；不要把`BASE_URL=/console/`拼接到API请求前缀。
4. Caddy域名站点必须将`/api`、`/api/*`和`/healthz`反向代理到`127.0.0.1:8000`并保留请求路径；`/console/*`提供静态控制台和SPA fallback。API路由必须位于通用静态文件/SPA fallback之前。
5. Caddy修改前备份配置，先执行`sudo caddy validate --config /etc/caddy/Caddyfile`；仅在验证成功且取得明确批准后reload。不得替换已有Caddy服务或覆盖PaperHarbor其他路由。
6. 确保`paperharbor.duckdns.org`在`API_ALLOWED_HOSTS`中，`API_WRITE_ALLOWED_ORIGIN`与浏览器实际HTTPS来源完全一致。若Caddy前还有CDN/代理，必须单独核实可信代理链。
7. 不要把任何密钥写入前端构建变量或静态文件。浏览器不持有API Key；登录密码只提交到同源HTTPS认证接口。

## 资金费率研究扫描器

`binance-funding-research.service`只扫描公开行情、读取历史资金费结算数据、生成EWMA下一期预测和机会快照，不执行模拟订单，也不连接交易账户。启用前在环境文件中设置`FUNDING_RESEARCH_ENABLED=true`及`FUNDING_RESEARCH_SYMBOLS`；数据库路径由unit配置为`/var/lib/binance-funding-research/funding_arbitrage_history.sqlite3`。该研究服务可与普通模拟runtime并行运行，因为它不持有模拟账户租约、不创建仓位；但它会消耗公开API请求预算。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now binance-funding-research.service
sudo systemctl status binance-funding-research.service
```


## 周期性K线归档服务

`binance-kline-archive.service`只访问币安公开行情并归档现货/永续K线，不连接账户。启用前必须在环境文件中明确设置`KLINE_ARCHIVE_ENABLED=true`、`KLINE_ARCHIVE_SYMBOLS`、`KLINE_ARCHIVE_MARKETS`、`KLINE_ARCHIVE_INTERVALS`和`KLINE_ARCHIVE_START_TIME_MS`；默认数据库路径由unit固定到`/var/lib/binance-ai-trader/market_history.sqlite3`。

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now binance-kline-archive.service
sudo systemctl status binance-kline-archive.service
```


## 周期性资金费结算历史归档服务

`binance-funding-history-archive.service`只调用公开历史资金费结算数据接口，并把事件幂等写入独立SQLite历史库。它不读取账户、不使用API密钥、不借币、不下单。服务使用独立的`binance-funding-archive`系统用户和`/var/lib/binance-funding-archive`状态目录；异常退出最多按systemd限流策略重启，不会影响纸面交易服务。

部署步骤：

1. 创建专用非登录系统用户：

```bash
sudo useradd --system --user-group --home /var/lib/binance-funding-archive --shell /usr/sbin/nologin binance-funding-archive
sudo install -d -m 0700 /etc/binance-ai-trader
```

2. 创建环境文件`/etc/binance-ai-trader/funding-history-archive.env`，仅配置公开数据归档参数：

```bash
FUNDING_HISTORY_ARCHIVE_ENABLED=true
FUNDING_HISTORY_ARCHIVE_SYMBOLS=BTCUSDT,ETHUSDT
FUNDING_HISTORY_ARCHIVE_POLL_SECONDS=3600
FUNDING_HISTORY_ARCHIVE_LOOKBACK_DAYS=365
FUNDING_HISTORY_ARCHIVE_MAX_PAGES=5
```

文件权限设为`0600`。数据库路径由systemd unit固定到`/var/lib/binance-funding-archive/funding_arbitrage_history.sqlite3`，不需要配置交易所凭证。

3. 安装并启动服务：

```bash
sudo install -m 0644 deploy/systemd/binance-funding-history-archive.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now binance-funding-history-archive.service
sudo systemctl status binance-funding-history-archive.service
sudo journalctl -u binance-funding-history-archive.service -f
```

4. 如需停止归档，执行`sudo systemctl disable --now binance-funding-history-archive.service`。下载分页有界，重复事件幂等；服务与纸面交易使用不同数据库和系统用户。


## AI研究worker（默认不启用）

仓库提供 `binance-ai-research.service` 和 `binance-ai-research.timer`。该worker只处理经过 `ResearchTaskQueue.enqueue_research` 白名单脱敏的研究任务，不读取交易账户、不连接Binance私有API、不创建或提交任何订单。timer模板每10分钟触发一次，每次最多处理3项；默认不启用，也不会因为部署项目自动启动。

安装步骤（仅在供应商资格、隐私政策、API Key、当期token费率和月度预算已由管理员核实后）：

1. 创建专用非登录用户和环境目录：

```bash
sudo useradd --system --user-group --home /var/lib/binance-ai-research --shell /usr/sbin/nologin binance-ai-research
sudo install -d -m 0700 /etc/binance-ai-trader
sudo install -d -o binance-ai-research -g binance-ai-research -m 0700 /var/lib/binance-ai-research
```

2. 创建 `/etc/binance-ai-trader/ai-research.env`，设置 `AI_ENABLED=true`、`AI_PRIMARY_PROVIDER`、可选 `AI_FALLBACK_PROVIDER`、对应API Key/模型、`AI_MONTHLY_BUDGET_USD`，以及每个启用模型的 `*_INPUT_PRICE_PER_MILLION_USD` 和 `*_OUTPUT_PRICE_PER_MILLION_USD`。价格必须核对供应商当期官方价格；文件权限设为0600，属主root。

3. 安装unit文件：

```bash
sudo install -m 0644 deploy/systemd/binance-ai-research.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/binance-ai-research.timer /etc/systemd/system/
sudo systemctl daemon-reload
```

4. 首次先手动执行一次服务并检查日志：

```bash
sudo systemctl start binance-ai-research.service
sudo journalctl -u binance-ai-research.service -n 100 --no-pager
```

5. 只有在人工确认配置、预算与研究任务来源后，才启用timer：

```bash
sudo systemctl enable --now binance-ai-research.timer
sudo systemctl status binance-ai-research.timer
```

停止时执行 `sudo systemctl disable --now binance-ai-research.timer`。AI服务不应与模拟交易执行权限共享凭据；API Key仅授予模型调用权限并保存在服务器环境文件/密钥管理器，不得提交仓库或放入前端。


## 服务器上线前检查清单（先观察，后模拟）

**推荐初始规格**：1–2 vCPU、2 GB RAM、40 GB SSD、Ubuntu 24.04 LTS（或受支持的同等级稳定发行版）。仅供少量用户、公开行情观察和低频研究使用；不要为了“低延迟”直接升级，先在目标区域实测行情接收延迟、丢包、重连和磁盘IO。月度总成本应控制在项目预算人民币250–280元内，VPS目标80–100元；购买前核对税费、流量、备份和续费价格，不自动升级套餐。

**网络边界**：
- 防火墙只开放SSH（优先密钥登录、禁用密码登录和root远程登录）以及确有需要的HTTPS 443；不对公网开放8000、数据库端口、Redis或SSH以外管理端口。
- SSH限制来源IP；如果无法固定来源，使用VPN/堡垒机，不要把FastAPI直接暴露公网。
- Nginx只代理到127.0.0.1:8000；证书自动续期并监控到期。API Host白名单必须匹配实际域名。
- 服务器只使用公开行情接口；不要创建或配置Binance真实交易/提币API Key。

**安装和启动顺序**：
1. 建立独立非root系统用户、受限目录、虚拟环境；安装固定依赖并核对仓库提交SHA。
2. 执行systemd模板静态检查（`systemd-analyze verify`），再执行文件权限、服务用户/组、目录和SQLite本地文件系统检查。
3. 先只运行公开行情观察/归档，不启动模拟执行；确认时钟同步、磁盘空间、日志轮转、备份和恢复流程。
4. API控制面只监听127.0.0.1；TLS反向代理、Host白名单、Nginx限流和管理员独立密钥配置完成后，才允许远程访问。
5. 再以统一200 USDT模拟资金启动模拟运行；核对余额、持仓、费用、资金费率结算和审计流水一致性。
6. AI研究worker单独使用`binance-ai-research`系统用户和`ai-research.env`，先手动运行一次；确认预算预留/结算和无凭证日志后，再人工启用timer。
7. 连续观察稳定性和风险告警；未经人工批准不得将AI研究候选策略提升到正式模拟策略。

**AI接口最小配置**：
- 主模型建议OpenAI API，DeepSeek备用；Kimi仅在确有需要且单独核对官方价格、服务资格和隐私条款后启用。主/备/影子模型共用同一个月度预算账本。
- `AI_ENABLED=false`为默认值。启用前必须明确填写`AI_MONTHLY_BUDGET_USD`及所有启用模型的当前官方输入/输出token单价；任一价格缺失时worker必须拒绝调用。
- API Key只放在`/etc/binance-ai-trader/ai-research.env`，权限0600、属主root；不得放进Git、聊天、前端`VITE_*`变量或Paper API环境文件。不要把交易所凭证放入AI worker。
- 首次预算设置应采用很小的美元月限额，并核对供应商账单币种、税费和汇率；项目AI费用不得突破整体月预算分配。预算账本拒绝超额预留，不允许自动充值或自动提高额度。
- AI只输出研究文本，不拥有工具调用、交易授权或策略自动发布权限。模型故障、预算不足、输入不合规时停止研究任务，不复用旧判断驱动新交易。

**资金保护和恢复**：
- 200 USDT只是统一模拟账本的初始记账余额，不代表真实资产，也不得拆分成多个独立模拟账户。
- 先备份数据库再升级；备份应加密、限制访问、异机保存并定期做恢复演练。订单、成交、费用、风控和审计数据不得按两年行情保留策略删除。
- 磁盘使用率达到70%告警、80%停止新增研究/归档任务；磁盘满、数据库损坏、时钟异常、行情过期、账本校验失败时全部fail-closed并暂停新开仓。
- 金字塔加仓继续关闭；真实下单、提币权限、真实账户凭证和真实交易执行模块均不部署。
- 任何故障恢复都先核对订单意图、成交事件、账户余额、持仓和费用；未知状态不自动补单、不推断成交。
 
**上线阻断项**：当前仍未完成真实主机systemd验证、网络与磁盘故障注入、备份恢复演练、完整统一账本接入、全策略成交原子性和真实两年历史数据验证。以上任一关键项未通过时，只能保持行情观察或受限模拟，不得宣布生产安全验收完成。


## 山寨币异动监控（只读研究服务）

`binance-altcoin-research.service`每5分钟扫描最多20个流动性达标的USDT永续合约，使用已收盘的5分钟K线生成研究预警；默认24小时成交额门槛为5,000,000 USDT。它只访问公开行情，不读取账户、不使用API Key、不创建模拟订单或真实订单。每轮结果写入独立JSONL日志，单文件上限50 MiB并保留3份轮转备份。

服务使用独立非登录账户`binance-altcoin-research`，仅可写入`/var/lib/binance-altcoin-research`。systemd限制CPU为35%、内存为384 MiB，并启用严格文件系统保护。安装脚本不会更新或覆盖`/opt/binance-ai-trader-v2`中的应用代码；部署目录必须先更新到包含监控模块的已审核版本。

在正式部署目录代码已更新、虚拟环境可正常导入监控模块后，从仓库运行：

```bash
sudo bash deploy/install_altcoin_research_service.sh
```

检查日志：

```bash
sudo journalctl -u binance-altcoin-research.service -n 80 --no-pager
```

查看数据：

```bash
sudo ls -lh /var/lib/binance-altcoin-research/
```

停止服务：

```bash
sudo systemctl disable --now binance-altcoin-research.service
```

不要为该服务添加交易所密钥、AI密钥、模拟账户数据库访问权限或公网API入口。


## 山寨币研究服务：受限代码同步

为避免直接覆盖生产目录，仓库提供 `deploy/sync_approved_altcoin_release.py`。它固定到已审核的 PR #177 合并提交，只同步监控模块及其明确依赖。默认只读检查；现有文件内容不同则整体拒绝，不覆盖任何文件；不删除文件，不触碰虚拟环境、环境配置、数据库、状态目录或前端文件。

先以普通 `ubuntu` 用户更新源码仓库的远端引用，再以root执行只读预检：

```bash
git -C /home/ubuntu/binance-ai-trader-v2 fetch origin main
sudo python3 /home/ubuntu/binance-ai-trader-v2/deploy/sync_approved_altcoin_release.py
```

只有预检列出的文件均为“待新增”或“已一致，跳过”，且没有冲突时，才执行写入：

```bash
sudo python3 /home/ubuntu/binance-ai-trader-v2/deploy/sync_approved_altcoin_release.py --apply
```

写入只通过原子方式新增缺失文件，属主为 `root:binance-trader`、权限为 `0640`；已有文件永不覆盖。若提示版本SHA不匹配或文件内容冲突，立即停止，不要手工强制覆盖；应先重新审查生产目录与仓库版本差异。同步后再执行本文件中的山寨币服务安装步骤。该脚本不重启或修改现有Paper API服务。
