AI 智能投资交易中心

一个集成多市场行情分析、AI 投资研究、模拟交易、风险控制和策略持续优化能力的智能投资系统。

项目目标是建立一个统一的 AI 智能投资平台，逐步支持股票市场与加密货币市场，通过数据分析、策略研究、历史回测和模拟交易，不断验证和改进投资策略。

核心原则：先模拟、再验证、后考虑实盘。

首次查看项目时，建议先阅读：[项目文件与文件夹中文说明](docs/文件目录中文说明.md)，可快速了解各目录、常见文件和测试文件的用途。

⸻

一、项目目标

打造一个具备以下能力的智能投资系统：

* 多市场行情采集与分析。
* AI 投资研究与策略生成。
* 自动识别市场机会和潜在风险。
* 多空双向策略研究。
* 动态止盈止损与仓位管理。
* 自动模拟交易。
* 策略分析、动态止损、做空审核和模拟开仓编排。
* 历史回测与策略评估。
* 交易复盘和策略持续优化。
* 严格的风险控制体系。

系统不以频繁交易为目标，而以长期稳定性、风险控制和策略有效性为核心。

二、支持的市场

1. 股票市场（后续开发）

* A股
* 港股
* 美股

规划功能：

* 行情分析。
* 财务数据分析。
* 公司公告和新闻研究。
* 行业板块分析。
* 资金流向分析。
* 企业基本面研究。

2. 加密货币市场（当前优先方向）

* Binance 币安现货。
* Binance USDT 永续合约。
* 主流币和山寨币扫描。

规划功能：

* 实时行情。
* 成交量分析。
* 订单簿和深度分析（已接入基础盘口价差、深度和预估滑点审核）。
* 链上数据分析。
* 资金费率分析与现货/永续合约对冲套利研究（公开历史数据采集/分页与SQLite存储、入场时点预测快照、防前视多结算回测、双腿模拟订单状态机、风险退出、SQLite模拟账户与双腿订单状态/事件恢复和EWMA研究基线/预测误差指标已建立；预测模型样本外验证、自动借币数据、盘口级撮合和长期验证仍待完成）。
* 未平仓合约量（Open Interest）分析。
* 强平数据分析。
* 异常价格和流动性监控。

三、核心功能模块

1. AI 市场分析中心

* 多周期行情分析。
* 趋势与市场结构识别。
* ATR 波动率分析。
* 支撑位和阻力位识别。
* 成交量与流动性分析。
* 新闻和重大事件研究。
* 多维度交易信号交叉验证。
* 做多、做空和观望决策。

2. 妖币早期异动识别中心

重点研究山寨币异常行情和潜在机会。

规划功能：

* 链上大户持仓变化。
* 钱包资金流向。
* 异常买入识别。
* 横盘吸筹特征分析。
* 假突破与扫流动性识别。
* 合约持仓量及资金费率异常。
* 流动性和控盘风险评估。
* 持续跟踪潜在异动币种。

异常评分仅用于风险研究，不直接代表上涨概率。

特别研究方向：

* 识别短时间暴涨数百个百分点的异常行情。
* 识别暴涨后买盘力量衰竭。
* 识别冲高失败和反转确认。
* 研究真实多头强平潮与价格反转之间的关系。
* 在反转得到确认后，评估是否存在做空机会。

禁止仅凭一根暴涨K线直接做空。

3. 动态止盈止损中心

* 市场结构识别。
* ATR 波动率分析。
* 流动性识别。
* 动态止损距离计算。
* 根据止损距离计算仓位。
* 分批止盈。
* 移动止损。
* 止损后等待新信号，不立即反手。

动态止损基本思路：

* 做多：参考结构低点下方的 ATR 缓冲。
* 做空：参考结构高点上方的 ATR 缓冲。
* 缓冲系数通过历史回测确定。

4. AI 模拟交易中心

* 自动模拟交易。
* AI 分析后人工确认交易。
* 规则策略模拟交易。
* 独立策略账户。
* 交易记录和盈亏统计。
* 账户净值与最大回撤统计。

初期加密货币模拟账户：

200 USDT

初期交易原则：

* 原则上同时只允许一个仓位。
* 每笔交易必须有止损。
* 普通模拟账户默认关闭做空；完整保证金、强平价和跳空损失模型验收前，不开放常规做空。
* 做空研究/测试如显式启用，仍必须经过专项审核。
* 山寨币必须使用小仓位。
* 止损后不立即反手。
* 手续费和滑点必须计入盈亏。

5. AI 自我学习与进化中心（后续开发）

* 自动记录每笔交易。
* 交易结果复盘。
* 失败原因分析。
* 错误数据库。
* 策略实验室。
* 新旧策略对比。
* 历史回测和样本外验证。
* 策略版本管理与回滚。

AI 可以提出改进方案，但不能擅自修改核心风险规则。

当前已具备确定性交易复盘、同窗口Walk-forward策略对比和多策略实验编排，为后续AI学习准备可核对的数据；尚未接入自动AI复盘、模型训练或自动策略修改。

6. 风险控制中心

* 严格止损和基于流动性目标的自动止盈。
* 仓位管理。
* 杠杆限制。
* 单笔风险控制。
* 每日亏损限制。
* 连续亏损保护。
* 手续费、滑点和资金费率计算。
* 行情异常保护。
* 网络中断保护。
* 流动性不足保护。

风险控制模块拥有最终否决权，任何 AI 策略都不能绕过风险审核。

四、软件架构规划

技术	主要用途
Python	行情采集、策略分析、交易系统
FastAPI	后端服务
React	前端界面
PostgreSQL	数据存储
WebSocket	实时行情
OpenAI API	AI 分析与策略研究
Binance API	公开行情数据
云服务器	持续运行与远程访问

以上为整体架构规划，具体技术尚需逐步集成。

五、软件使用方式规划

* Windows 电脑：开发、配置和管理。
* 手机：查看行情、账户、预警和交易记录。
* 云服务器：全天候运行。
* 浏览器：统一软件入口。

六、开发原则

1. 初期只进行模拟交易，不连接真实交易账户下单。
2. 任何交易都必须经过风险检查。
3. 山寨币严格控制仓位，谨慎做空。
4. 不允许无止损开仓。
5. 不允许 AI 擅自取消核心风险规则。
6. 所有交易和策略修改必须留有记录。
7. 新策略必须经过历史回测和模拟验证。
8. 行情数据过期或连接异常时，禁止新开仓。
9. API 密钥和账户凭证不得上传到 GitHub。
10. 策略不能使用未来数据。
11. 不能只根据历史盈利判断策略是否有效。
12. 只有经过长期验证，才考虑开放真实交易权限。

七、当前项目开发状态

目前项目优先建设加密货币交易系统的基础后端。

已建立的模块：

* backend/market_data/：行情采集、数据验证、缓存和监控，并提供只读币安公开API连通性检查。
* backend/strategy/：趋势、ATR、市场结构、流动性、成交量和决策分析；另有资金费率套利研究服务与成本评估器，要求独立预测快照、数据新鲜度和负费率方向的现货借币确认。
* 山寨币异动研究初版：支持早期价量异动、急涨放量、冲高衰竭和潜在反转阶段识别，对触发异动预警的候选币附带未平仓量变化与资金费率背景（普通候选币跳过该组额外请求以控制接口调用量）；既可扫描用户观察名单，也可按币安24小时公开统计筛选高流动性USDT山寨币，每轮最多扫描50个；提供单次扫描CLI和持续监控JSONL日志，只输出研究预警，不会自动做空。
* backend/risk/：仓位计算、动态止损、做空审核和交易风险检查。
* backend/trading/：模拟交易、交易记录、绩效统计和确定性结构化复盘；资金费率套利包含独立SQLite模拟账户、可恢复双腿订单状态机、现货/永续公开盘口快照、逐档深度撮合和按基础币数量配对的模拟执行（仍不连接真实下单接口）。
* backend/backtest/：历史K线回测、多空交易成本模拟、止损/止盈、风险收益比门槛、绩效统计、Walk-forward样本外验证、同窗口策略结果对比和多策略实验编排。
* tests/：自动化测试。
* .github/workflows/：自动化测试流程。

注意：

上述模块并不意味着所有规划功能均已完成。具体实现程度以代码、测试和实际联调结果为准。

目前仍需继续完成：

* 使用更广泛、独立且未参与策略优化的真实历史数据进行跨市场环境验证。
* 各模块的生产级部署与长时间运行验证（基础行情到模拟开仓链路已完成，自动化测试已覆盖主要边界）。
* 币安真实公开行情接口的持续联调与运行监控（已增加公开API连通性检查命令，仍需在真实网络环境中运行）。
* WebSocket 长时间稳定性测试。
* 基础策略分析、订单簿风控和币安公开行情到模拟交易的单次编排已集成；真实网络联调和长期运行验证仍待完成。
* 账户级每日亏损、连续亏损、止损后观察冷却和可选账户状态持久化已加入模拟交易；默认止损后冷却5分钟，可配置。
* 长期模拟交易验证。

AI 自我学习系统、完整妖币异动识别中心（链上资金流、资金费率、未平仓量和强平数据等）、股票市场研究和软件前端仍属于后续开发方向；妖币异动中心目前已具备基于K线价量的研究初版。

八、开发路线

第一阶段：建立项目基础架构

完成 Python 项目结构、自动化测试和基础模块。

第二阶段：接入币安公开行情

完成现货、合约、WebSocket 和历史K线数据处理。

第三阶段：完善模拟交易系统

完成开仓、平仓、止损、手续费、滑点和交易记录。

第四阶段：完善动态止盈止损

完成市场结构、ATR、仓位计算和风险审核集成。

第五阶段：开发历史回测系统

完成多空双向回测、交易成本模拟、最大回撤统计和样本外验证。

第六阶段：完善妖币早期异动识别

基于K线价量的早期异动、急涨、衰竭和潜在反转研究初版已建立；继续接入链上资金流、资金费率、未平仓量、强平数据，并使用独立历史样本校准阈值。

第七阶段：开发 AI 自我学习系统

实现交易复盘、策略实验、版本管理和优化建议。

第八阶段：加入 A股、港股、美股研究模块

逐步扩展多市场行情和基本面研究。

第九阶段：建设统一软件界面

完成电脑和手机端访问。

第十阶段：部署云服务器

实现持续运行、远程访问和预警。

第十一阶段：长期模拟验证与系统优化

通过不同市场环境、长期模拟交易和独立测试数据验证系统。

只有达到预先设定的安全和稳定性标准，才考虑下一阶段。

⸻

九、项目愿景

我们希望建立的不只是一个自动买卖的程序，而是一个能够理解市场、识别风险、持续学习、不断验证自身策略的 AI 智能投资系统。

它可以寻找机会，但不能为了交易而交易。

它可以提出策略，但不能凌驾于风险控制之上。

它可以不断学习，但不能通过修改规则来掩盖亏损。

长期目标：建立一个以数据为基础、以风险控制为核心、以 AI 为辅助决策能力的智能投资系统。


## 运行山寨币公开行情监控器（Docker）

当前可独立部署的是**只读公开行情研究监控器**，不是自动交易服务。

Linux服务器首次运行：

```bash
mkdir -p data
sudo chown -R 10001:10001 data
docker compose up -d --build
docker compose logs -f altcoin-monitor
```

停止服务：

```bash
docker compose down
```

监控器默认每5分钟筛选并扫描最多20个高流动性USDT山寨币，结果写入 `data/altcoin_scan_history.jsonl`，日志按50MB上限轮转并保留3份备份。可在 `docker-compose.yml` 中调整周期、扫描数量和成交额门槛。

该容器不需要币安API密钥，不读取账户，不会下单。真实行情连通性仍需通过公开API smoke test 或手动扫描工作流验证。


### 普通模拟账户多实例保护（可选）
普通模拟账户默认仍采用单服务实例部署。需要启用SQLite账户租约时，可设置：

```bash
PAPER_REQUIRE_ACCOUNT_LEASE=true
```

启用后，PaperTradingService会获取账户租约，并由后台守护心跳在线程空闲期间按租约TTL约三分之一的间隔自动续租；每次账户写入前仍会主动续租，SQLite写事务还会再次核验租约owner和有效期，避免租约检查与提交之间被其他实例接管。租约默认有效期为60秒，可在构造PaperTradingService时通过`account_lease_ttl_seconds`调整。调用`service.close()`会先停止心跳线程，再释放租约；心跳续租失败时服务会永久进入fail-closed状态，不会自动抢回租约。

租约丢失后旧实例会拒绝继续写入，不会自动抢回租约。服务空闲超过租约期限后，其他实例可以接管；旧实例下一次写操作会失败。生产部署应统一通过PaperTradingService操作账户，不要绕过服务直接调用PaperTrader或无账户归属的旧式订单写入接口。该保护仍属于模拟账户基础设施，不代表实盘交易已获准。


### 普通模拟账户备份、校验与恢复

账户数据库支持SQLite在线备份；备份文件会校验数据库完整性、外键、账户快照JSON、订单intent哈希、订单事件状态链与成交量语义，并核对持仓引用的开仓/平仓订单是否属于同一账户、交易对/方向及累计成交量是否一致。恢复只能写入**全新路径**，不会覆盖当前数据库；如果备份中仍有有效账户租约，恢复会被拒绝。

在仓库根目录执行：

```bash
# 在线备份（目标文件必须不存在）
python -m backend.trading.paper_account_backup backup \
  --database data/paper_trading.sqlite3 \
  --output backups/paper-$(date +%Y%m%d-%H%M%S).sqlite3

# 独立校验备份
python -m backend.trading.paper_account_backup verify \
  --backup backups/paper-YYYYMMDD-HHMMSS.sqlite3

# 恢复到新的数据库路径（先停止旧服务，并确认租约已过期）
python -m backend.trading.paper_account_backup restore \
  --backup backups/paper-YYYYMMDD-HHMMSS.sqlite3 \
  --destination data/paper_trading-restored.sqlite3

# 紧急暂停新开仓（即使服务持有租约也允许；不会自动撤销已有订单）
python -m backend.trading.paper_account_backup pause \
  --database data/paper_trading.sqlite3 \
  --account-key default \
  --reason "risk control"

# 恢复新开仓（若服务仍持有有效租约则会拒绝，先停止服务或通过服务实例恢复）
python -m backend.trading.paper_account_backup resume \
  --database data/paper_trading.sqlite3 \
  --account-key default

# 只读查看账户快照、暂停状态、活动订单和暂停/恢复审计记录
python -m backend.trading.paper_account_backup status \
  --database data/paper_trading.sqlite3 \
  --account-key default

# 紧急平掉普通模拟账户当前持仓（仅模拟账本；必须显式确认）
python -m backend.trading.paper_account_backup emergency-close \
  --database data/paper_trading.sqlite3 \
  --account-key default \
  --confirm PAPER-EMERGENCY-CLOSE
```

恢复完成后，先检查订单恢复核对报告和账户净值，再由运维人员显式切换服务配置。恢复命令不会自动切换数据库、重放活动订单或启动交易。建议将备份复制到独立磁盘/主机，并定期执行校验；单机备份不能替代异地灾备。


## 安全审计与实盘限制

当前版本安全检查记录及实盘前阻断项见 [SECURITY_AUDIT.md](SECURITY_AUDIT.md)。当前仅支持 paper 模式，不得配置或使用真实交易密钥。

## 普通模拟交易持续运行入口（显式启用）

新增 `backend.trading.paper_runtime` 作为普通模拟账户的应用层生命周期入口。它与只读山寨币研究监控器分开部署，**默认关闭**，不会因安装依赖、构建镜像或启动其他监控服务而自动运行。

先复制 `.env.example` 中的对应配置到运行环境。推荐先使用分析观察模式：

```bash
export TRADING_MODE=paper
export LIVE_TRADING_ENABLED=false
export PAPER_RUNTIME_ENABLED=true
export PAPER_RUNTIME_EXECUTE=false
export PAPER_RUNTIME_SYMBOLS=BTCUSDT,ETHUSDT
python -m backend.trading.paper_runtime
```

分析模式只拉取公开K线、计算策略结果并记录日志，不创建模拟订单。确认行情、策略和风险输出稳定后，若要启用**模拟成交**，再显式设置：

```bash
export PAPER_RUNTIME_EXECUTE=true
python -m backend.trading.paper_runtime
```

运行器约束：

- 仅支持 `TRADING_MODE=paper`，强制拒绝 `LIVE_TRADING_ENABLED=true`；不读取或使用私有API密钥，也没有真实下单客户端。
- 必须显式配置 `PAPER_RUNTIME_SYMBOLS`，最多20个唯一交易对；支持5m、15m、1h K线。
- 默认执行多周期趋势确认：5m基础周期核对15m/1h，15m核对1h/4h，1h核对4h/1d；可通过 `PAPER_RUNTIME_CONFIRMATION_INTERVALS` 显式覆盖。任一高周期数据缺失、过期、时间错位或方向冲突时只返回HOLD，不创建模拟订单。
- 可选通过 `PAPER_STRATEGY_REGISTRY_PATH` 与 `PAPER_STRATEGY_ID` 加载注册表中已人工批准的激活版本；两个变量必须同时配置且策略必须已有active版本。运行器只允许加载趋势/ATR/成交量和最低风险收益比参数，不能通过策略注册表修改账户风险限额、租约或实盘开关。
- 新账户初始余额沿用普通PaperTrader默认值 **200 USDT**；已存在账户会恢复其持久化快照，不会重置余额。
- 账户租约在运行器中强制启用；单仓位约束和普通账户默认禁空保持不变。BTC/ETH以外的交易对统一按山寨币风险规则评估。
- 自动启动永续ticker与实时深度WebSocket，并启动独立REST持仓保护线程；深度未同步/过期时策略开仓会被拒绝。
- 任一执行就绪检查失败、活动订单未决或账户需要人工对账时，停止策略扫描，不自动重放订单。
- 收到SIGINT/SIGTERM时先停止行情生产者，等待回调线程退出，再停止持仓保护并释放账户租约；若行情线程无法退出则拒绝释放租约。
- `PAPER_RUNTIME_SCAN_INTERVAL_SECONDS`默认300秒（允许60–3600秒）；持仓保护默认每5秒检查一次。
- 当前运行器不负责自动解决重启后未决订单，也不提供交易所真实成交核对。运行前应检查账户状态和备份；长期运行还需真实网络环境、磁盘故障及进程强杀演练。

该入口仅是受控的模拟运行骨架，不代表策略已盈利或已达到实盘标准。建议先保持 `PAPER_RUNTIME_EXECUTE=false` 观察，再由运维人员显式启用模拟成交。
### Linux systemd部署模板（先分析、后模拟）

仓库提供 `deploy/systemd/binance-paper-runtime.service`。模板使用独立系统用户、独立Python虚拟环境、只读系统目录、私有临时目录和仅可写的账户状态目录；服务退出码区分正常停止/需人工对账与运行故障，`Restart=on-failure`不会因账户未决订单而反复自动启动。

部署前需按实际路径调整模板中的仓库目录，并创建专用用户和虚拟环境：

```bash
sudo useradd --system --home /nonexistent --shell /usr/sbin/nologin binance-trader
sudo install -d -o root -g root -m 0755 /opt/binance-ai-trader-v2
sudo install -d -o root -g binance-trader -m 0750 /etc/binance-ai-trader
cd /opt/binance-ai-trader-v2
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

创建 `/etc/binance-ai-trader/paper-runtime.env`，并至少写入：

```ini
TRADING_MODE=paper
LIVE_TRADING_ENABLED=false
PAPER_RUNTIME_ENABLED=true
PAPER_RUNTIME_EXECUTE=false
PAPER_RUNTIME_SYMBOLS=BTCUSDT,ETHUSDT
PAPER_RUNTIME_KLINE_INTERVAL=5m
PAPER_RUNTIME_SCAN_INTERVAL_SECONDS=300
PAPER_RUNTIME_POSITION_GUARD_SECONDS=5
PAPER_ORDER_DB_PATH=/var/lib/binance-ai-trader/paper_orders.sqlite3
PAPER_ACCOUNT_KEY=paper-main
```

环境文件应由root拥有、组为 `binance-trader`，权限设为 `0640`；不要写入真实API密钥。安装并启动服务：

```bash
sudo chown root:binance-trader /etc/binance-ai-trader/paper-runtime.env
sudo chmod 0640 /etc/binance-ai-trader/paper-runtime.env
sudo install -m 0644 deploy/systemd/binance-paper-runtime.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now binance-paper-runtime
sudo systemctl status binance-paper-runtime
sudo journalctl -u binance-paper-runtime -f
```

第一次部署必须保持 `PAPER_RUNTIME_EXECUTE=false`。只有分析模式在目标Linux服务器上稳定运行、日志与风险输出经检查后，才由运维人员将环境文件中的该值显式改为 `true` 并重启服务，以进行模拟成交。systemd模板尚未在真实服务器上安装验收；请先在隔离测试机验证用户权限、目录路径、网络访问和SIGTERM关闭行为。

### 历史行情归档

可使用 `python -m backend.market_data.kline_archive_cli` 将币安现货或USDT永续公开历史K线按交易对和周期归档到SQLite。归档支持幂等写入、内容冲突拒绝、哈希校验和缺失周期查询。该工具只获取公开行情，不连接账户、不执行交易。具体参数见 [backend/market_data/README.md](backend/market_data/README.md)。


### FastAPI控制面（可选）

配置至少24字符的随机 `PAPER_API_KEYS` 和 `PAPER_ADMIN_KEYS`（每项可用逗号分隔最多5把轮换密钥；旧版 `PAPER_API_KEY`/`PAPER_ADMIN_KEY` 仍兼容），并启用 `PAPER_RUNTIME_ENABLED=true` 后，可用 `python -m backend.api.server` 在同一进程中启动PaperTradingRuntime和FastAPI。轮换时保留新旧密钥并行有效，验证新密钥后再撤销旧密钥；每次更新环境变量后都需受控重启。默认只监听 `127.0.0.1:8000`，建议仅通过本机反向代理和TLS对外；CORS默认关闭，TrustedHost按 `API_ALLOWED_HOSTS` 限制。API使用单worker，不能同时启动 `binance-paper-runtime.service` 与 `binance-paper-api.service`，因为它们会争用同一模拟账户租约。

- `GET /healthz`：公开存活检查。
- `GET /api/v1/runtime/status`、`/api/v1/market-data/health`、`/api/v1/paper/account`、`/api/v1/paper/orders`：需要 `Authorization: Bearer PAPER_API_KEYS` 中任一有效密钥。
- `GET /api/v1/paper/review`：基于已平仓交易生成证据引用复盘、亏损聚类和待验证实验假设；不会自动修改策略。
- `GET /api/v1/funding-arbitrage/opportunities`：只读查询历史资金费率研究候选与预测快照，不代表执行或开仓。
- `POST /api/v1/paper/pause`、`POST /api/v1/paper/resume`：需要独立 `PAPER_ADMIN_KEYS` 中任一有效密钥和 `X-Operator-ID`；暂停只阻止新开仓，不会自动撤销订单或平仓。

API不提供真实下单接口，OpenAPI文档默认关闭。未配置密钥或未注入PaperTradingService时，受保护路由失败关闭。


### React监控控制台

`frontend/`提供React模拟交易仪表盘：只读API密钥用于查看账户/行情/订单，独立管理员密钥用于暂停或恢复新开仓；凭证仅保留在页面内存中。开发、构建和部署说明见 [frontend/README.md](frontend/README.md)。前端CI单独执行依赖审计与生产构建。


策略参数候选与审批可通过 `python -m backend.strategy.registry_cli` 管理；候选参数版本不可变，晋级/回滚均要求具名审批及当前版本CAS，详见 [backend/strategy/README.md](backend/strategy/README.md)。激活版本在受控重启PaperTradingRuntime后加载，不支持运行时热更新。


### 资金费率套利研究扫描器

可选启用 `python -m backend.strategy.funding_research_runtime`，必须显式设置 `FUNDING_RESEARCH_ENABLED=true` 并提供交易对。运行器从已归档的实际结算事件生成下一期EWMA预测，调用资金费套利准入评估，并将市场快照、预测和候选结果写入历史数据库。它是**研究扫描器**，不创建模拟仓位、不执行双腿订单、更不会连接真实交易账户。样本不足、预测过期、借币确认缺失或成本后收益不达标时均保持HOLD。


账户级组合风险预算由`backend.risk.portfolio_risk.PortfolioRiskManager`负责，并在普通模拟开仓登记订单前执行。默认遵循单仓位、总敞口/单币20%、山寨币5%、组合止损风险0.5%；若未提供相关系数，系统会标记未知，不会假定资产低相关。


资金费率套利行情快照增加跨来源时间对齐：现货本地接收时间与永续交易所事件时间差超过10秒时拒绝评估；基差异常仅作为告警，不会自动变成交易信号。


### 资金费率套利纸面执行运行器

`backend/strategy/funding_arbitrage_paper_runtime.py` 将研究运行器通过历史资金费与预测准入生成的完整候选，交给现货/永续公开订单簿深度模拟器，再由独立的 `FundingArbitragePaperTrader` 记入纸面账本。每轮最多尝试一个候选；账户已有未平仓组合、破产或权益耗尽时不扫描开仓。候选必须仍标记为 `eligible` / `SIMULATED_CANDIDATE`，且交易对必须与研究报告一致。

运行器默认关闭，必须显式设置 `FUNDING_PAPER_EXECUTION_ENABLED=true`。盘口接收时间偏差、最大盘口年龄、滑点和深度档数均有上限配置。执行仅使用公开盘口数据，不读取账户凭证、不创建交易所订单、不连接真实账户。异常后不自动重试，以免未知记账结果被重复执行。

当前以200 USDT独立模拟账户运行，默认单腿名义金额上限为账户权益的10%（20 USDT）；研究扫描默认示例为19.9 USDT，为成交滑点预留空间，避免实际成交名义金额越过风险上限。已完成合格候选到纸面开仓、实际资金费结算、持仓风险监控和双腿纸面退出的统一总控。空仓时才扫描候选；持仓时只执行结算与风险管理。结算使用稳定事件ID幂等记账，批次不完整或账本结果未知时完成当轮风险检查后停止总控并要求人工对账，不自动重放。研究/纸面执行运行器必须使用同一隔离的资金费模拟账户，不能与普通方向性PaperTrader混用。

启动前必须同时显式启用研究扫描与纸面执行，并确保历史资金费数据库已积累有效结算样本：

```bash
export FUNDING_RESEARCH_ENABLED=true
export FUNDING_PAPER_EXECUTION_ENABLED=true
export FUNDING_PAPER_DB_PATH=data/funding_arbitrage_paper.sqlite3
export FUNDING_PAPER_ACCOUNT_KEY=funding-arbitrage-paper
export FUNDING_RESEARCH_NOTIONAL_USDT=19.9
export FUNDING_PAPER_MAX_NOTIONAL_PERCENT=0.10
export FUNDING_PAPER_SETTLEMENT_MAX_EVENTS_PER_CYCLE=50
export FUNDING_PAPER_POSITION_POLL_SECONDS=10
export FUNDING_PAPER_REENTRY_COOLDOWN_SECONDS=3600
export FUNDING_PAPER_MAX_LOSS_USDT=1.0
# 必须根据选定的纸面保证金模型填写，运行器不会猜测币安合约分档：
# export FUNDING_PAPER_SPOT_COLLATERAL_RATE=...
# export FUNDING_PAPER_PERPETUAL_INITIAL_MARGIN_RATE=...
# export FUNDING_PAPER_PERPETUAL_MAINTENANCE_MARGIN_RATE=...
python -m backend.strategy.funding_arbitrage_paper_runtime
```



#### systemd部署模板（可选）

仓库提供 deploy/systemd/binance-funding-paper-runtime.service，使用独立系统用户、状态目录、只读系统文件保护和 Restart=no。部署者应先复制并编辑 .env.example，启用研究/纸面执行并填写三项保证金假设；不需要也不应配置交易所API密钥。

```bash
sudo useradd --system --home /var/lib/binance-funding-paper --shell /usr/sbin/nologin binance-funding-paper
sudo install -d -m 0750 /etc/binance-ai-trader
sudo install -m 0600 .env.example /etc/binance-ai-trader/funding-paper.env
sudoedit /etc/binance-ai-trader/funding-paper.env
sudo install -m 0644 deploy/systemd/binance-funding-paper-runtime.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now binance-funding-paper-runtime.service
sudo journalctl -u binance-funding-paper-runtime.service -f
```

若服务因对账/未知状态退出，先执行 sudo systemctl disable --now binance-funding-paper-runtime.service，检查日志和模拟账本并完成人工对账；确认安全后再手动 enable --now。不要配置自动重启，也不要在未对账时等待下次开机自动启动。

该入口只连接公开现货/永续盘口、公开已结算资金费事件与独立资金费模拟账本；没有交易所账户凭证或真实下单路径。持仓存在时，每轮先补记实际结算事件；若数据暂不可用则暂停新开仓并等待下一轮，若结算结果未知则停止运行、禁止自动重试。持仓存在时，总控每10秒刷新公开双腿行情、补记实际资金费并执行风险检查；默认单次最大净亏损1 USDT、基差偏离阈值1%、最长持仓72小时，触发后仅执行双腿模拟平仓。平仓后默认观察冷却1小时，避免立即重新入场。启动时必须提供现货抵押率、永续初始保证金率和维持保证金率，数值应来自部署者选定的纸面保证金模型；缺失或不合理时运行器拒绝启动。标记权益使用模拟现金余额加双腿未实现价格损益；不读取真实账户保证金，也不代表币安真实分档或清算规则。行情过期时不使用旧价，平仓结果未知或结算需对账时停止并要求人工检查。该流程仍是模拟验证系统，不得当作真实交易或收益保证。


## 发布与变更记录
- [更新日志](CHANGELOG.md)
- [发布、版本标签与回滚流程](docs/发布与回滚流程.md)

- [Linux服务账户与数据目录权限隔离](docs/服务账户与权限隔离.md)
