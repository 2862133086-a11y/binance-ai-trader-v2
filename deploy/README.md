# Linux模拟运行部署

## 第一阶段：独立控制 API（不启动交易运行时）

第一阶段只部署独立的 `binance-control-api.service`。它运行 `python -m backend.api.control_server`，只监听 `127.0.0.1:8000`，不启动 `PaperTradingRuntime`、不连接交易所私有 API、不加载交易所凭证，也不创建订单。运行状态应为 `disconnected / paper_only`。

**第一阶段禁止启动**：
- `binance-paper-api.service`（旧入口会启动 Paper Runtime + API）
- `binance-paper-runtime.service`
- 任何真实交易、自动执行、研究worker或策略执行服务

这两个旧 unit 保留给后续经过单独验收的模拟阶段；本阶段不停止、不重启、不覆盖它们，也不修改现有 Caddy 配置。

### 0. 从已审查提交构建独立发布目录（只构建，不安装/启动）

服务器现有工作仓库可继续保留在 `/home/ubuntu/binance-ai-trader-v2`。不要把它移动到 `/opt`，不要复制旧的 `.venv`，也不要覆盖仓库中的未跟踪文件。先确认目标 `/opt/binance-ai-trader-v2` 尚不存在，再从仓库根目录执行：

```bash
sudo deploy/scripts/stage-control-api-release.sh <完整40位提交SHA>
```

脚本只从 `feat/isolated-control-api` 获取提交，并要求指定提交确实属于该分支；随后用 `git archive` 导出精确提交（不包含工作树未跟踪文件），在 `/opt` 下新建临时发布目录，以系统 `nobody` 账户（不持有仓库所有者的 SSH 凭据）重新创建独立 Python 虚拟环境、安装固定依赖、执行 `npm ci` 和前端构建，随后移除构建用 `node_modules` 并验证移动后的 Python 环境，最后以同文件系统原子重命名发布到 `/opt/binance-ai-trader-v2`。发布目录由root拥有，服务账户只读。失败时只清理脚本自身创建的私有临时目录。

该脚本拒绝覆盖已存在的目标目录；不会修改 `/home/ubuntu` 仓库或其现有 `.venv`，不会创建密钥、安装/启用systemd unit、启动服务、修改Caddy或防火墙，也不会启动Paper Runtime。运行前仍须人工确认指定SHA对应的PR提交和CI状态。发布目录构建成功不代表可以启动服务。

### 1. 创建专用服务用户和环境文件

在服务器仓库目录（默认 `/opt/binance-ai-trader-v2`）执行。先创建专用非登录系统账户，再生成独立密钥：

```bash
sudo deploy/scripts/setup-control-api-account.sh
sudo bash deploy/scripts/generate-control-api-keys.sh
```

账户脚本只创建专用系统组和不可登录用户；若同名账户已存在但身份配置不符合要求，会拒绝修改。它不会安装软件、创建密钥、安装 systemd unit 或启动服务。

控制 API 凭据使用独立目录 `/etc/binance-ai-trader-control-api/`，不与其他服务共用 `/etc/binance-ai-trader/`，避免为了控制 API 的组读取权限而改变其他服务密钥目录的权限。实际环境文件路径为 `/etc/binance-ai-trader-control-api/control-api.env`。生成脚本只在目录不存在时创建目录；若目录已存在，则必须已是空目录且属主/权限完全正确，否则拒绝接管或修改。环境文件只放控制 API 的认证密钥和监听/限流设置。生成脚本使用 Python `secrets` 生成两把互不相同的256位密钥：一把只读密钥写入 `PAPER_API_KEYS`，另一把以 `risk-admin` 身份写入 `PAPER_ADMIN_OPERATOR_KEYS`。脚本以独占创建方式写入文件（拒绝覆盖已有文件），权限为 `root:binance-control-api 0640`，并确保服务组可以遍历配置目录；密钥值不会打印到终端。若目标文件已存在，脚本会停止，不能为了重新生成而覆盖旧密钥。丢失密钥时应按轮换流程更换，而不是尝试恢复原值。

首次交付密钥时，在确认当前终端为本人私密会话、没有启用终端录屏/会话日志后，执行一次：

```bash
sudo bash deploy/scripts/reveal-control-api-keys-once.sh
```

脚本要求交互式终端和明确输入 `DISPLAY ONCE`，仅允许 root 读取权限正确的凭据文件，并通过原子创建的 root-only 标记确保只显示一次；密钥只输出到当前终端，不接受重定向/管道。请直接复制到可信密码管理器，再分别粘贴到 HTTPS 控制台的只读密钥和管理员密钥输入框。不要截图、录屏、复制到聊天或保存到 shell 历史。若显示中断或密钥丢失，必须轮换，不得删除一次性标记来重放。管理员 JSON 结构示例：

```text
PAPER_ADMIN_OPERATOR_KEYS='{"risk-admin":"<独立随机密钥>"}'
```

必须保留 `PAPER_REQUIRE_INDIVIDUAL_ADMIN_KEYS=true`，并确保 `PAPER_ADMIN_KEYS` 为空。不要把真实密钥粘贴到聊天、Git、终端截图或前端变量中。环境目录权限必须为 `root:binance-control-api 0750`，环境文件最终权限必须为 `root:binance-control-api 0640`。生成脚本只创建凭据文件，不安装/启动控制 API，也不启用 Paper Runtime。后续轮换时采用短暂双密钥重叠：先在服务端配置新密钥并重启控制 API，再更新网页使用的新密钥，确认后移除旧密钥并再次重启；管理员密钥应按独立操作员ID分别配置。当前网页尚不支持密钥自助管理，不能在网页中直接创建或撤销密钥。不要在该文件配置 `BINANCE_API_KEY`、交易所密钥、AI供应商密钥、`PAPER_RUNTIME_ENABLED` 或 `PAPER_RUNTIME_EXECUTE`。

### 2. 预检并安装独立 systemd unit

确认仓库和虚拟环境位于 `/opt/binance-ai-trader-v2`，依赖已安装，且控制 API 专用环境文件已填写有效密钥。然后：

```bash
cd /opt/binance-ai-trader-v2
sudo deploy/scripts/preflight-control-api.sh
sudo deploy/scripts/install-control-api.sh
sudo systemctl status binance-control-api.service --no-pager
```

安装脚本会验证专用用户、环境文件权限、systemd unit 和 Python 源文件；随后只安装并启动 `binance-control-api.service`，并执行本机健康检查。若启动或健康检查失败，会自动停用这个新 unit。脚本不会启动/停止旧 Paper Runtime、研究worker，不会更改防火墙、Caddy 或其他 Agent。

### 3. Host 白名单、Caddy 与反向代理

应用的 TrustedHost 白名单固定为 `127.0.0.1`，因此 Caddy 必须将上游 Host 改写为 `127.0.0.1`。仓库提供 `deploy/caddy/control-api.Caddyfile.example` 模板，但**不会自动安装或覆盖服务器现有 Caddyfile**。

域名 `paperharbor.duckdns.org` 的DNS A记录已指向服务器，HTTPS证书已验证。将模板合并到现有Caddy配置前，仍须核对线上Caddyfile、备份并保留其他站点；不要直接覆盖配置。Caddy 可为域名自动申请/续期 HTTPS 证书；当前生产域名为 `paperharbor.duckdns.org`，DNS A记录与Caddy自动HTTPS已验证；但现有站点仍将 `/api` 返回503占位响应。接入前必须先备份并精确合并反向代理规则，保留其他Caddy站点与Agent，不得直接覆盖Caddyfile，也不得开放公网8000端口。模板会把公网 `/healthz` 隐藏；本机健康检查仍可访问。

Caddy 会设置 `X-Forwarded-For`，但控制 API 明确不信任任何转发头：同机其他本地进程也能连接 loopback 并伪造该头。为避免伪造客户端地址绕过限流，经 Caddy 代理的请求共用一个内存限流桶；这是第一阶段接受的保守限制。不要把 Uvicorn 的 `proxy_headers` 打开，也不要将 `forwarded_allow_ips` 设置为 `*`。控制 API 仍只监听 loopback。

### 4. 健康检查、回滚与边界

- `deploy/scripts/control-api-healthcheck.sh` 只检查本机 `/healthz` 是否返回 `status=ok`、`mode=paper_only`。
- `/healthz` 不需要认证、不参与限流，只表示进程存活；它**不代表**模拟运行时在线、行情正常或账本一致。
- 失败回滚：`sudo deploy/scripts/rollback-control-api.sh`。它只停止并禁用新建的 `binance-control-api.service`，不会停止其他服务、删除环境文件或触碰 Caddy。
- API 运行状态用只读密钥请求 `/api/v1/runtime/status`；第一阶段预期 `disconnected`。账户和订单业务路由在没有运行时服务时应返回 `503`。
- API 8000 端口只允许本机访问；远程访问必须先完成域名、TLS、Caddy 配置审查和网络访问控制。CORS 默认关闭。

### 5. 旧版 Paper API（不要用于第一阶段）

`binance-paper-api.service` 的 ExecStart 是 `python -m backend.api.server`，会启动旧的 Paper Runtime + API 组合，并读取 `paper-runtime.env`。它不是独立控制 API。不要把本节之后的旧模拟运行说明用于第一阶段，也不要为了安装新控制 API 而停用或重启它。

## 运行模式选择（后续模拟阶段）

同一模拟账户同一时刻只能由一个PaperTradingRuntime持有账户租约。后续模拟阶段二选一：

- 仅后台模拟运行：`binance-paper-runtime.service`
- 后台模拟运行 + 旧版FastAPI控制面：`binance-paper-api.service`

**不要同时启用这两个旧 unit。** 第一阶段独立控制 API 不持有模拟账户租约，不替代上述运行时，也不应与它们混为一谈。

## 数据目录

systemd通过`StateDirectory=binance-ai-trader`提供`/var/lib/binance-ai-trader`可写目录。SQLite数据库、归档文件和备份应放在该目录或明确配置的受控路径中。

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

## 前端与反向代理（Caddy）

- 前端构建：`cd frontend && npm ci && npm run build`。
- 当前服务器已有 Caddy，不安装或覆盖 Nginx，也不自动修改 Caddyfile。
- 独立控制 API 的 Caddy 示例为 `deploy/caddy/control-api.Caddyfile.example`。只在域名和 DNS 已确认后人工合并；上游必须保持 `127.0.0.1:8000`，并设置 `header_up Host 127.0.0.1`。
- Caddy 与 API 必须在同一台主机。Uvicorn 不信任 `X-Forwarded-For`，以防本机其他进程伪造客户端地址；因此所有经 Caddy 访问的用户共用一个内存限流桶。
- 不要把 API/admin 密钥放入 `VITE_*`变量或静态文件；浏览器分别输入密钥，凭证只驻留页面内存。
- 没有域名和证书时，保持 API 仅本机访问；不要对公网开放8000端口。



## Caddy托管网页版（现有服务器优先使用此模板）

deploy/caddy/dashboard.Caddyfile.example 是静态前端 + 独立控制 API 的完整示例。它不会自动修改现有 Caddy 配置，必须先确认域名 DNS 指向本机、HTTPS证书可正常签发，再人工合并到现有 Caddyfile：

1. 在 /opt/binance-ai-trader-v2/frontend 执行 npm ci && npm run build，确认 frontend/dist/index.html、manifest.webmanifest、图标和 Service Worker 均存在。
2. 将模板中的 CONTROL_API_DOMAIN 替换为实际域名，并将配置块人工合并到现有 Caddyfile；不要覆盖现有站点或其他Agent的配置。
3. 模板只把 /api 和 /api/* 转发到 127.0.0.1:8000，其余路径由 Caddy 托管 frontend/dist，并回退到 index.html 支持前端路由。/healthz 对公网返回404。
4. API上游Host固定改写为127.0.0.1；控制API继续只监听loopback，公网不得开放8000端口。
5. 检查 caddy validate 后再平滑 reload；随后用HTTPS验证首页、PWA manifest、静态资源、API认证和未授权响应。任何失败都恢复原Caddyfile并reload。
6. CSP限制脚本、连接和资源来源；上线验收仍需在真实iPhone Safari检查添加到主屏幕、图标、刷新和凭证清除行为。

不要把任何密钥写入前端环境变量、静态构建产物或URL。网页可先展示登录界面和断开状态；控制API仍保持runtime disconnected，不启动模拟交易执行服务。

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
- 当前主机使用 Caddy；控制 API 的公网反代只有在域名和 HTTPS 条件满足后才人工配置。API Host 白名单保持 `127.0.0.1`，由 Caddy 改写上游 Host。
- 服务器只使用公开行情接口；不要创建或配置Binance真实交易/提币API Key。

**安装和启动顺序**：
1. 建立独立非root系统用户、受限目录、虚拟环境；安装固定依赖并核对仓库提交SHA。
2. 执行systemd模板静态检查（`systemd-analyze verify`），再执行文件权限、服务用户/组、目录和SQLite本地文件系统检查。
3. 先只运行公开行情观察/归档，不启动模拟执行；确认时钟同步、磁盘空间、日志轮转、备份和恢复流程。
4. API控制面只监听127.0.0.1；TLS反向代理、Host改写和管理员独立密钥配置完成后，才允许远程访问。公网反代请求共享一个保守的限流桶。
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
