# Linux模拟运行部署

## 运行模式选择

同一模拟账户同一时刻只能由一个PaperTradingRuntime持有账户租约。二选一：

- 仅后台模拟运行：`binance-paper-runtime.service`
- 后台模拟运行 + FastAPI控制面：`binance-paper-api.service`

**不要同时启用这两个unit。** 两者使用同一数据库和账户租约；同时启动时第二个实例应因租约冲突失败关闭。

## API控制面部署

1. 按项目README准备Python虚拟环境、依赖和`binance-trader`非root系统用户。
2. 复制`deploy/systemd/binance-paper-api.service`到`/etc/systemd/system/`。
3. 创建`/etc/binance-ai-trader/paper-runtime.env`，至少设置：
   - `PAPER_RUNTIME_ENABLED=true`
   - `PAPER_RUNTIME_EXECUTE=false`
   - `PAPER_RUNTIME_SYMBOLS=BTCUSDT,ETHUSDT`
   - `PAPER_API_KEYS=`与`PAPER_ADMIN_KEYS=`：两个不同角色的密钥环，逗号分隔，每环最多5把，每把至少24字符；旧版`PAPER_API_KEY`/`PAPER_ADMIN_KEY`仍可作为回退
   - 可选：`PAPER_ALERT_OPERATOR_KEYS=`：JSON对象，将独立操作员ID映射到至少24字符的不同密钥；未配置时告警确认/解决/重试接口保持关闭
   - `API_ALLOWED_HOSTS=localhost,127.0.0.1`
   - `API_HOST=127.0.0.1`
   - 可选：`PAPER_API_RATE_LIMIT_REQUESTS=120`、`PAPER_API_RATE_LIMIT_WINDOW_SECONDS=60`、`PAPER_API_RATE_LIMIT_MAX_CLIENTS=10000`，用于进程内客户端IP令牌桶限流
4. 确保环境文件权限为`0600`，目录权限为`0700`，文件归属`root:binance-trader`。
5. 若此前启用了后台runtime unit，先停用它，再启用API unit：

```bash
sudo systemctl disable --now binance-paper-runtime.service
sudo systemctl daemon-reload
sudo systemctl enable --now binance-paper-api.service
sudo systemctl status binance-paper-api.service
```

6. 默认API只监听本机回环地址。需要远程访问时，应先配置TLS反向代理、严格Host白名单和网络访问控制；不要直接把8000端口暴露到公网。CORS默认关闭。API另有进程内IP令牌桶限流（默认120次/60秒、最多跟踪10000个客户端）；它不跨worker/主机共享，不能替代Nginx/网关限流。

## API权限

- `PAPER_API_KEYS`只允许读取运行状态、行情健康、模拟账户和订单；`PAPER_ADMIN_KEYS`单独用于暂停/恢复新开仓。
- 轮换时先将新旧密钥同时放入对应密钥环并受控重启，验证新密钥可用后，再移除旧密钥并再次重启。密钥环不支持在线热更新。
- 暂停只阻止新开仓，不自动撤单、不强制平仓；已有订单和仓位必须人工复核。
- API不提供真实交易下单路由。实盘凭证不应配置在此服务中。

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

## 前端与Nginx

1. 在项目目录执行`cd frontend && npm install && npm run build`。
2. 将`deploy/nginx/binance-paper.conf`复制到Nginx配置目录，替换`paper.example.com`及证书路径；配置API_HOST仍为`127.0.0.1`，并将域名加入`API_ALLOWED_HOSTS`。
3. Nginx托管`frontend/dist`并把`/api`、`/healthz`代理到本机FastAPI。示例包含TLS、CSP、HSTS、Referrer-Policy、Permissions-Policy和基础API速率限制。
4. 不要把API/admin密钥放入`VITE_*`变量或静态文件；浏览器分别输入密钥，凭证只驻留页面内存。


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
