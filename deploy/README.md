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
   - `PAPER_API_KEY=`与`PAPER_ADMIN_KEY=`：两个不同的高熵随机密钥，各至少24字符
   - `API_ALLOWED_HOSTS=localhost,127.0.0.1`
   - `API_HOST=127.0.0.1`
4. 确保环境文件权限为`0600`，目录权限为`0700`，文件归属`root:binance-trader`。
5. 若此前启用了后台runtime unit，先停用它，再启用API unit：

```bash
sudo systemctl disable --now binance-paper-runtime.service
sudo systemctl daemon-reload
sudo systemctl enable --now binance-paper-api.service
sudo systemctl status binance-paper-api.service
```

6. 默认API只监听本机回环地址。需要远程访问时，应先配置TLS反向代理、严格Host白名单和网络访问控制；不要直接把8000端口暴露到公网。CORS默认关闭。

## API权限

- `PAPER_API_KEY`只允许读取运行状态、行情健康、模拟账户和订单。
- `PAPER_ADMIN_KEY`单独用于暂停/恢复新开仓。
- 暂停只阻止新开仓，不自动撤单、不强制平仓；已有订单和仓位必须人工复核。
- API不提供真实交易下单路由。实盘凭证不应配置在此服务中。

## 数据目录

systemd通过`StateDirectory=binance-ai-trader`提供`/var/lib/binance-ai-trader`可写目录。SQLite数据库、归档文件和备份应放在该目录或明确配置的受控路径中。

## 前端与Nginx

1. 在项目目录执行`cd frontend && npm install && npm run build`。
2. 将`deploy/nginx/binance-paper.conf`复制到Nginx配置目录，替换`paper.example.com`及证书路径；配置API_HOST仍为`127.0.0.1`，并将域名加入`API_ALLOWED_HOSTS`。
3. Nginx托管`frontend/dist`并把`/api`、`/healthz`代理到本机FastAPI。示例包含TLS、CSP、HSTS、Referrer-Policy、Permissions-Policy和基础API速率限制。
4. 不要把API/admin密钥放入`VITE_*`变量或静态文件；浏览器分别输入密钥，凭证只驻留页面内存。


## 资金费率研究扫描器

`binance-funding-research.service`只扫描公开行情、读取历史资金费结算数据、生成EWMA下一期预测和机会快照，不执行模拟订单，也不连接交易账户。启用前在环境文件中设置`FUNDING_RESEARCH_ENABLED=true`及`FUNDING_RESEARCH_SYMBOLS`；数据库由unit固定写入`/var/lib/binance-ai-trader/funding_arbitrage_history.sqlite3`。该研究服务可与普通模拟runtime并行运行，因为它不持有模拟账户租约、不创建仓位；但它会消耗公开API请求预算。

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
