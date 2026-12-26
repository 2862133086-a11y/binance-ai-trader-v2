# 行情数据模块（Market Data）

## 一、模块目标

负责获取、接收、验证、监控和缓存市场行情，为策略分析、风险控制和模拟交易提供可靠的数据。

本模块初期只使用币安公开行情接口，不涉及真实账户交易。

## 二、当前文件结构

- `binance_public.py`：币安现货公开行情接口。
- `alpaca_stocks.py`：Alpaca美股公开行情REST/WebSocket适配器（仅行情，不调用券商交易接口）。
- `cross_market_context.py`：严格按共同UTC时间戳对齐的加密/美股收益相关性研究工具，不补值、不推断资金流。
- `binance_futures.py`：币安 USDT 永续合约公开价格、订单簿深度、24小时市场统计、未平仓量和资金费率接口。
- `binance_websocket.py`：WebSocket 实时行情接收、断线重连和异常行情处理。
- `binance_agg_trade_history.py`：通过币安公开接口有界分页获取永续合约历史聚合成交，并校验成交ID连续性。
- `../trading/agg_trade_queue_replay.py`：校验公开逐笔聚合成交事件，并按历史主动成交量进行限价队列纸面回放；前置队列仍是显式假设。
- `data_validator.py`：行情数据、价格和时间戳验证。
- `kline_integrity_checker.py`：K线完整性、周期、时间戳和 OHLCV 数据检查。
- `kline_provider.py`：K线数据获取、校验、缓存和有界历史区间分页。
- `market_data_cache.py`：行情价格和K线缓存。
- `market_data_monitor.py`：行情数据监控。
- `price_anomaly.py`：异常价格跳变识别。
- `__init__.py`：Python 模块初始化文件。


缺口恢复建议由应用层的工作线程调度，避免阻塞 WebSocket 接收线程：

```python
import threading

def handle_gap(gap):
    threading.Thread(
        target=client.reconcile_from_public_rest,
        args=(gap["symbol"],),
        daemon=True,
    ).start()

client = BinanceFuturesWebSocket(on_gap=handle_gap)
```

REST 查询失败或返回交易对/时间戳无效时，该币种会继续保持隔离，直到下一次成功恢复。

## 美股公开行情（独立资产类别）

美股行情接入说明见 [US_EQUITIES.md](US_EQUITIES.md)。当前提供Alpaca Market Data API的最新成交、最新报价、历史K线及WebSocket成交/报价/分钟K线事件。默认使用IEX数据源；IEX是单一交易所数据，不能代表全美股市场成交量或完整盘口。SIP全市场综合行情需要对应订阅权限。行情统一标记为`asset_class=us_equity`，并记录交易所事件时间、本地接收时间和feed来源。

FastAPI只读端点`GET /api/v1/equities/quotes`和React控制台美股观察表已接入。服务端需要配置`ALPACA_API_KEY`、`ALPACA_SECRET_KEY`及可选`ALPACA_STOCK_FEED`；凭据不得放在浏览器。未配置数据源时端点返回503，不伪造报价。

**当前边界：** 这一步只完成行情接入和跨市场观察，不等于美股模拟交易已经完成。美股需要在同一个统一模拟账户中建立USD现金子余额（不是独立美股账户），并实现交易日历/盘前盘后、停牌、公司行动、股数/零股、报价单位、佣金/监管费用、做空借券与限制、股票订单簿成交模拟等专用模型。统一账户设计见`backend/trading/UNIFIED_PORTFOLIO.md`。完成这些并通过测试前，不允许美股自动模拟开仓，更不会接入券商真实下单。

## 三、已实现的基础功能

### 1. 行情获取

- 获取币安现货公开价格。
- 获取币安 USDT 永续合约公开价格。
- 获取币安 USDT 永续合约买卖盘深度快照。
- 获取USDT永续合约24小时涨跌幅、报价成交额和最新价格，用于公开观察名单筛选。
- 获取历史未平仓量变化和最近资金费率，提供杠杆拥挤度研究背景；杠杆上下文会拒绝过期的OI数据、超过24小时的资金费率记录、未来时间戳和间隔过大的OI序列；这些数据不直接产生交易信号。
- 接收 WebSocket 实时行情。
- 支持 WebSocket 断线重连。
- 通过交易所事件时间检测 ticker 长时间缺口；缺口发生后该币种进入隔离状态，后续 WebSocket tick 不再写入可信缓存，直到调用方用公开 REST 快照调用 `reconcile_symbol` 或 `reconcile_from_public_rest` 完成恢复。

### 2. 数据验证

- 检查价格是否合法。
- 检查时间戳是否合法。
- 检查K线 OHLCV 数据。
- 检查K线周期是否正确。
- 识别重复、缺失、倒退和未收盘的K线；历史区间支持分页拉取并执行跨页连续性校验。
- 对异常价格跳变进行识别。

### 3. 数据缓存与监控

- 缓存实时价格。
- 按交易对和周期管理K线数据。
- 监控行情数据状态。
- 对异常行情进行候选记录和后续确认处理。

## 四、后续待开发功能

- WebSocket ticker 缺口检测和公开 REST 快照恢复入口已实现；调用方应在 `on_gap` 回调中安排非阻塞任务并调用 `reconcile_from_public_rest`。不要在行情回调线程内同步执行网络请求。该模块不擅自创建后台线程，以便由运行环境统一管理线程生命周期。
- K线历史数据缺口检测已实现；当整批K线缺失周期时拒绝缓存，自动按缺失时间范围分页补数仍需后续开发。
- 行情数据延迟和过期检测。
- REST 与 WebSocket 行情交叉验证。
- 现货 ticker、永续 ticker/订单簿/24小时统计/未平仓量/资金费率、资金费率套利快照/历史结算数据，以及 K 线公开 REST 请求均使用统一有界重试：网络错误、HTTP 429 和 5xx 最多重试配置次数；遵守不超过5秒的 Retry-After 等待上限；HTTP 418 封禁不自动重试。统一请求权重预算、跨端点配额调度和熔断仍待实现。
- 多交易所行情数据支持。
- 资金费率和未平仓量基础接口已实现；仍需进行历史数据覆盖、延迟和稳定性验证。
- 主动买卖成交数据和强平订单数据。
- WebSocket 订单簿增量维护已实现，并可通过 PaperTradingService 的 `depth_websocket` 注入供模拟执行使用；长期深度流动性变化监控仍待实现。
- WebSocket价格异常候选通过REST独立报价二次确认后，才允许触发模拟账户退出。

## 五、与其他模块的关系

行情数据模块为以下模块提供数据：

- `strategy/`：趋势、ATR、市场结构、成交量和交易信号分析。
- `risk/`：风险判断、止损和仓位计算。
- `trading/`：模拟交易价格更新和止损触发。
- `backtest/`：历史行情数据和回测输入。

## 六、数据安全原则

1. 未通过数据验证的行情不得直接用于交易决策。
2. 异常价格不能直接作为正常行情更新。
3. 行情缺失、过期或不完整时，应允许策略暂停交易。
4. 现货与合约行情必须明确区分。
5. 不得使用未来数据进行历史回测。
6. 行情数据异常时，优先保护账户安全，而不是强行产生交易信号。

## 七、开发原则

行情数据的准确性优先于交易频率。

在完成自动化测试后，还需要进行币安真实公开行情接口联调、WebSocket 长时间稳定性测试和数据完整性验证，才能进一步用于长期模拟交易。


公开行情连通性检查

可在已安装项目依赖、具备网络连接的环境中运行：

```bash
python -m backend.market_data.public_api_smoke_test --symbol BTCUSDT
```

该检查依次验证最新价格、订单簿、24小时统计、未平仓量/资金费率背景和5分钟历史K线，并输出每个端点的耗时。它只访问公开行情，不需要API密钥，不连接账户，也不会下单。自动化单元测试通过不等于真实网络检查已经通过；真实环境需单独运行该命令。


也可在GitHub仓库的 **Actions** 页面手动运行 `Public Binance Market Smoke Test`，输入交易对（默认 `BTCUSDT`）。该工作流只读公开行情，无需配置Secrets或交易API密钥；结果会显示各公开端点是否连通。


### 资金费率套利专用公开行情快照

`funding_arbitrage_market_data.py` 只读取现货价格、永续 mark/index 价格、最近已结算费率、下一次结算时间和币安资金费规则。它会把历史 `lastFundingRate` 与未来预测值明确分开：`predicted_funding_rate` 始终为 `None`，必须由独立预测数据提供。永续快照使用交易所返回的时间戳，超过30秒或位于未来的快照会被拒绝；特殊结算间隔优先使用 `fundingInfo`，未列出的合约按币安默认8小时规则标记来源。该模块不确认现货借币可用性。


### 历史资金费结算事件数据

`get_historical_funding_settlement_events` 可按交易对和时间范围读取币安已结算资金费率及永续标记价格，并为每个结算事件匹配结算前最后一根已收盘的现货1分钟K线。为控制公共API请求量，单次最多50个结算事件。返回的现货价格是回测代理值（结算前一分钟收盘价），不是交易所精确结算现货成交价；任何事件缺少完整K线、时间错位或价格无效时，整批返回错误，不输出不完整数据。该接口只提供数据采集，不会自动生成预测费率。


### 资金费率套利历史数据持久化

`funding_arbitrage_history_store.py` 使用本地 SQLite 保存实际结算事件和预测快照。实际结算事件以交易对+结算时间作为唯一键，重复且内容一致时幂等写入，冲突数据拒绝覆盖；预测快照记录预测生成时间、目标结算时间、预测值和来源，目标时间必须晚于预测生成时间。回测可按时间范围分别读取实际结算和预测快照；`latest_forecast_as_of` 可按目标结算时间和入场时点只返回当时已生成的最新预测，拒绝读取入场之后生成的预测，避免前视泄漏。数据库建议放在 Docker 的持久化 `/app/data` 卷中；该存储不负责自动采集、备份或预测模型训练。


历史结算事件可用命令行下载并写入 SQLite：

```bash
python -m backend.market_data.funding_arbitrage_history_cli \
  --symbol BTCUSDT \
  --start-time-ms 1700000000000 \
  --end-time-ms 1700100000000 \
  --max-events 100 \
  --database data/funding_arbitrage_history.sqlite3
```

该命令只访问币安公开行情，不需要 API 密钥或账户权限；支持50至200个事件的有界分页。达到上限时会返回 `next_start_time_ms`，可从该游标继续下载；任何中途网络/数据错误都会丢弃本次未完成批次，不报告为完整成功。数据库文件应放在持久化数据卷中。

### 定时增量资金费历史归档

`backend.market_data.funding_arbitrage_history_runtime`提供默认关闭的持续归档运行器。首次启动时按配置回看窗口补齐历史事件；后续每轮从SQLite中该交易对最后一条已存结算事件之后继续下载，分页游标只在整批数据成功写入后推进。单轮每个交易对最多处理配置数量的分页；达到上限时报告 `partial` 和下一游标，下轮继续。一个交易对的网络/数据故障不会阻止其他交易对归档，写入失败时保留原游标并在下一轮重试。SQLite唯一键保证重复下载幂等，内容冲突拒绝覆盖。

运行器只读取币安公开历史资金费与结算前现货K线，不读取账户、不需要API密钥、不生成交易指令。默认关闭，必须显式配置 `FUNDING_HISTORY_ARCHIVE_ENABLED=true`：

```bash
export FUNDING_HISTORY_ARCHIVE_ENABLED=true
export FUNDING_HISTORY_ARCHIVE_SYMBOLS=BTCUSDT,ETHUSDT
export FUNDING_HISTORY_ARCHIVE_DB_PATH=data/funding_arbitrage_history.sqlite3
export FUNDING_HISTORY_ARCHIVE_POLL_SECONDS=3600
export FUNDING_HISTORY_ARCHIVE_LOOKBACK_DAYS=365
export FUNDING_HISTORY_ARCHIVE_MAX_PAGES=5
python -m backend.market_data.funding_arbitrage_history_runtime
```

每个交易对最多20个，初次回看30至3650天，轮询间隔60至86400秒，单轮分页1至20页。SQLite路径应位于持久化数据卷；该运行器不替代异地备份、数据集版本管理或独立历史数据质量审计。






### 永续 diff depth WebSocket 自动协调

`BinanceFuturesDepthWebSocket` 将 `@depth@100ms` 增量流、本地 `FuturesOrderBookSynchronizer` 和公开 REST 1000 档快照协调起来。连接打开后后台获取快照，WebSocket 事件在快照到达前先进入有界缓冲；WebSocket 断线/错误会使本地簿立即失效，并通过连接 epoch 阻止旧连接的迟到快照覆盖新连接状态；事件时间戳超过配置的最大订单簿年龄、序列断档、缓冲溢出或快照衔接失败时，本地簿不可读取并安排后台重新取快照。恢复成功后才通过 `on_book` 发布可信簿。消费者应通过 `get_book(symbol)` 读取；默认本地簿最大年龄为5秒，超过阈值会 fail closed 并安排 REST 恢复，阈值可在构造器中配置。底层同步器也会返回基于 monotonic 时钟的 `age_ms`。调用方通过 `run_forever()` 运行连接，通过 `stop()` 停止；停止时也会立即使本地簿失效。回调可能在 WebSocket 线程或快照工作线程执行，应快速返回并将重计算交给应用自己的任务队列。该组件仅提供公开行情，不下单，也不自动把深度数据接入策略或模拟撮合。

示例：

```python
from backend.market_data.binance_depth_websocket import BinanceFuturesDepthWebSocket

client = BinanceFuturesDepthWebSocket(
    ["BTCUSDT"],
    on_book=lambda book: print(book["last_update_id"], book["bids"][:3]),
    on_gap=lambda event: print("订单簿恢复事件：", event),
)
try:
    client.run_forever()
finally:
    client.stop()
```

### 永续 diff depth 本地订单簿同步

`FuturesOrderBookSynchronizer` 维护 U 本位永续 diff depth 的本地订单簿。启动时先调用 `add_event` 缓冲 WebSocket 深度事件，再将 REST 深度快照传给 `load_snapshot`；首个衔接事件按 `U <= lastUpdateId + 1 <= u` 校验，后续事件按 `pu == previous_u` 校验。数量为零的档位会删除，价格档位使用 Decimal 精度维护。序列断档、缓冲溢出、交叉盘口或快照无法衔接时立即清空可信簿并拒绝输出，必须重新获取 REST 快照。内部状态由可重入锁保护，允许 WebSocket 事件与后台快照恢复线程安全交互。该类目前是独立数据同步组件，尚未接入 WebSocket 客户端自动订阅/快照调度，也不直接驱动交易策略或模拟成交。

### 套利双腿订单簿深度

`get_funding_arbitrage_order_book(symbol, market_type="spot"|"perpetual", limit=100)` 分别读取币安现货或U本位永续公开深度，验证更新编号、买卖盘顺序、价格数量和交叉盘口。返回的 `timestamp_ms` 是本机收到响应的时间，不是交易所逐笔事件时间；必须配合双腿快照年龄限制使用。接口只读公开市场，不需要API密钥，也不代表订单簿一定能在实际下单时保持不变。


`get_funding_arbitrage_order_books(symbol, limit=100, max_receive_skew_ms=1500)` 并行获取两条腿盘口，任一端点失败、交易对不一致、时间戳无效或本机接收时间偏差超限时，整体返回错误，避免将不完整或不同步的两腿快照交给模拟撮合。


行情质量快照

`MarketDataMonitor.snapshot()`输出收到/接受/拒绝计数、拒绝原因分布、每个交易对最后行情时间、数据年龄和healthy/stale状态，并对超过配置最大延迟的交易对生成stale_market_data告警。`PaperTradingService.get_market_data_health()`与普通模拟运行器结果暴露该快照，供后续API/仪表盘使用。计数器可独立重置而不清除最后可信行情状态。


现货/永续历史K线归档

`KlineArchiveStore`按market/symbol/interval/open_time建立唯一键，支持spot与futures分开归档、幂等重复写入、内容冲突拒绝、SHA-256完整性校验、时间范围读取、覆盖范围查询和缺失周期检测。`BinanceSpotKlineProvider`与永续provider共享分页、重试和K线完整性检查。

示例下载并归档指定历史区间：

```bash
python -m backend.market_data.kline_archive_cli \\
  --market spot --symbol BTCUSDT --interval 1h \\
  --start-time-ms 1704067200000 --end-time-ms 1706745600000
```

数据存入被Git忽略的 `data/market_history.sqlite3`；命令只读取公开行情，不需要API密钥，也不触发交易。


定时增量归档

`backend.market_data.kline_archive_runtime`提供默认关闭的周期性归档运行器。必须显式设置 `KLINE_ARCHIVE_ENABLED=true`，并提供交易对、市场、周期及起始毫秒时间戳。每轮按SQLite最后归档开盘时间续传，单轮分页数和请求数量有界；支持现货与USDT永续公开端点，不读取账户凭证、不执行交易。可通过环境变量配置后执行：

```bash
python -m backend.market_data.kline_archive_runtime
```

运行器只保留最近一轮报告，长期运行不会无限累积历史结果。单机SQLite适合本地研究归档，不等于异地备份或多主机分布式归档。


跨来源现货/永续报价监控

`cross_source_monitor.py`对比现货报价本地接收时间与永续交易所事件时间，默认最大时间差10秒；超限时资金费率套利市场快照直接失败关闭。基差超过5%会产生basis_deviation告警，但不直接视为套利机会或下单信号。由于现货ticker端点不提供同类事件时间，spot_observed_at_ms是本地接收时间近似值，不等同于交易所原始事件时间。


### 历史市场数据质量报告

`backend.market_data.market_data_quality.build_market_data_quality_report`只读检查指定交易对/周期的现货与永续K线覆盖、缺失周期、双市场时间对齐、最新K线新鲜度、资金费事件覆盖、借币利率/可借额度快照新鲜度，以及同步数据集版本哈希。报告会区分error与warning，例如K线缺失/错位、未来时间戳、陈旧行情、资金费事件缺失、借币历史缺失和数据集哈希错误。它不修复、不前向填充，也不会把缺少的借币利率当作零成本。

可运行JSON报告CLI：

```bash
python -m backend.market_data.market_data_quality \
  --symbol BTCUSDT --interval 5m \
  --start-time-ms 1704067200000 --end-time-ms 1706745599999 \
  --kline-db data/market_history.sqlite3 \
  --funding-db data/funding_arbitrage_history.sqlite3 \
  --borrow-db data/borrow_rate_history.sqlite3 \
  --dataset-db data/funding_datasets.sqlite3
```

当前为只读质量报告和命令行告警，不是持续运行的Web仪表盘，也不自动发送通知或修复数据。


### 聚合成交ID与历史查询范围说明

币安 USDⓈ-M `GET /fapi/v1/aggTrades` 文档将 `a` 定义为聚合成交ID，并说明 `fromId` 为包含起点；文档没有承诺聚合成交ID必须逐个连续。因此读取器只拒绝ID倒退和冲突重复，对向前跳号保留 `id_gap_count` 与 `id_sequence_contiguous=false` 元数据，不把跳号直接认定为数据损坏。队列回放会显式标记观测ID跳号及覆盖不确定性，研究报告也保留该标记。官方文档还说明聚合成交包含RPI订单，且不提供独立标记；因此聚合数量不能直接等同于普通订单簿可见的主动成交量，回放警告会明确提示该限制。

按当前币安接口文档，USDⓈ-M aggTrades REST接口仅支持查询最近48小时内的成交历史。分页读取器还受单轮页数上限约束；返回 `complete=false` 表示本轮达到分页上限，必须按 `next_from_id` 续传。若需要更长时间的连续历史，应从现在开始持续归档，或使用币安公开历史数据文件；不能把该REST接口描述为任意年份的历史回溯接口。


### Binance Vision 多年历史K线归档

`binance_vision_archive.py` 从固定官方域名 `data.binance.vision` 下载月度ZIP，支持现货与USD-M永续K线。解析器只在内存中读取ZIP，不解压到任意文件路径；限制压缩文件大小、解压大小、CSV行数和成员数，校验OHLCV及时间顺序，并排除未收盘K线。归档复用 `KlineArchiveStore`，由SQLite事务、唯一键、SHA-256和内容冲突拒绝保护。

批量下载示例（最多120个月，按实际数据可用性返回404月份）：

```bash
python -m backend.market_data.binance_vision_archive_cli \
  --market futures --symbol BTCUSDT --interval 1m \
  --start-month 2022-01 --end-month 2025-12 \
  --database data/market_history.sqlite3
```

### 实时聚合成交归档

`AggTradeArchiveStore` 将公开USD-M aggTrade按交易对和聚合成交ID写入SQLite，重复数据幂等，冲突内容拒绝覆盖；记录成交ID跳号、来源和SHA-256。完整性扫描按批次读取，避免长期数据库全量载入内存。

`BinanceAggTradeArchiveStream` 订阅 `@aggTrade` WebSocket流，连接中断后指数退避重连；检测到ID跳号时优先尝试从公开REST aggTrades接口补漏，补漏失败仍保存观测事件并显式标记未恢复缺口。REST补漏仍受最近48小时限制。运行入口默认关闭：

```bash
export AGG_TRADE_ARCHIVE_ENABLED=true
export AGG_TRADE_ARCHIVE_SYMBOLS=BTCUSDT,ETHUSDT
export AGG_TRADE_ARCHIVE_DB_PATH=data/agg_trade_history.sqlite3
python -m backend.market_data.agg_trade_archive_runtime
```

该归档只读取公开行情，无需API密钥，不连接账户、不发送订单。监控输出包含连接状态、最后事件时间、事件延迟、静默时长和未恢复缺口；运行中每60秒输出一次健康快照。K线周期归档仍由现有 `kline_archive_runtime` 负责；历史Vision下载与实时WebSocket归档是互补数据源，不应把任一来源的成功等同于所有交易对/周期完整。


实时成交库与K线库分开保存，默认路径分别为 `data/agg_trade_history.sqlite3` 和 `data/market_history.sqlite3`，避免高频逐笔写入与K线归档互相争用同一个SQLite文件。aggTrade写入默认保留512 MiB磁盘余量；空间不足时停止写入并告警，不静默丢弃或伪报成功。


Linux长期运行可使用 `deploy/systemd/binance-agg-trade-archive.service`，它与现有K线归档服务分开运行，二者均使用独立于模拟账户的 `binance-market-archive` 服务用户和 `/var/lib/binance-market-archive` 目录，并读取只含公开行情配置的 `/etc/binance-ai-trader/data-archive.env`，不继承模拟交易服务的账户/操作员凭证。可参考 `deploy/data-archive.env.example` 创建该环境文件；安装前必须明确设置 `AGG_TRADE_ARCHIVE_ENABLED=true` 与交易对列表；服务模板不会替用户自动启用。安装后可通过 `systemctl status binance-agg-trade-archive` 和 `journalctl -u binance-agg-trade-archive` 检查连接、延迟和缺口告警。


### Binance Vision 多年历史 aggTrades

`binance_vision_agg_trade_archive.py` 支持导入 USD-M Futures 月度 `aggTrades` 文件。该数据包含聚合成交ID、价格、数量、底层成交ID范围、时间戳和买方Maker标记；导入器校验成交ID单调递增、事件时间不倒退，允许并记录公开文件中出现的ID跳号。ZIP在内存中读取，CSV按最多10000条一批写入独立SQLite数据库；每批事务提交，重复导入幂等，意外中断后可重跑，已成功批次不会重复计数。单文件限制压缩大小512 MiB、解压大小4 GiB、记录数2000万，防止异常文件耗尽资源。

批量归档示例：

```bash
python -m backend.market_data.binance_vision_agg_trade_archive_cli \
  --symbol BTCUSDT --start-month 2022-01 --end-month 2025-12 \
  --database data/agg_trade_history.sqlite3 --batch-size 5000
```

Binance公开历史数据文件可能存在未发布月份或已知缺失/ID跳号；404月份单独报告，ID跳号保留为覆盖不确定性，不能擅自补成连续记录。此数据适合长期成交研究和队列敏感性回放，但aggTrades仍不是完整订单簿增量、撤单记录或本策略自身订单回报。

每个完整处理的月度aggTrades文件还会写入不可变来源清单，保存文件名、ZIP SHA-256、记录数及首尾聚合成交ID；同名文件内容变化时拒绝覆盖，避免历史数据源被静默替换。分批导入中途失败时，已提交批次保留且不登记“完整文件”；重新运行同一月份会幂等跳过已存在记录，成功后再登记清单。

注意：Binance Vision现货K线自2025-01-01起使用微秒时间戳，而项目内部统一使用毫秒。导入器会识别微秒时间戳并规范化为毫秒；开盘/收盘时间单位混用会拒绝导入。USD-M Futures历史K线按官方格式保留毫秒时间戳。

### 滚动两年历史数据保留

项目公开市场历史数据统一按UTC日历滚动保留最近两年。archive_retention.py计算两年前的精确UTC截止时间（闰日安全处理）；archive_retention_cli.py按截止时间清理现货/永续K线、公开aggTrade、资金费率结算/预测/机会快照及借币历史快照。清理使用SQLite事务，截止时间边界本身保留。

默认提供三个独立权限的systemd清理服务和每日定时器：
- binance-market-data-retention.timer：由binance-market-archive账户清理K线和aggTrade历史库。
- binance-borrow-history-retention.timer：由binance-trader账户清理借币历史库。
- binance-funding-history-retention.timer：由binance-funding-archive账户清理独立资金费历史库。

资金费率研究扫描器使用独立的binance-funding-research账户和数据目录；Paper API仅通过专用SupplementaryGroups访问该研究数据库，不与研究服务共享模拟账户目录。

安装后分别启用对应timer。清理服务只访问本服务账户拥有的数据目录，不联网；aggTrade来源文件SHA-256清单保留为不可变来源证据。模拟账户/订单账本、风险与告警审计、策略审批和实验注册表不会被清理。执行清理前，运维方仍需确保没有正在使用超过两年数据的回测/研究任务；若任务需要旧数据，应先完成任务或使用独立的受控数据副本。清理代码提交不代表已在用户服务器启用定时器。


## 告警失败通知的持久化自动重试

`SQLiteAlertAuditLog.schedule_retry` 可将已记录为failed的通知加入SQLite持久化重试队列。调用方使用 `AlertRetryWorker.run_once(limit=...)` 定期调度，不会启动无限循环或自行休眠。队列采用SQLite事务领取任务、processing租约和过期租约回收，多个worker共享同一数据库时同一时刻只有一个worker可领取未过期任务。

失败后使用有界指数退避，达到最大次数后标记exhausted；成功后标记delivered。每次重试保留原始失败事件，并创建新的投递审计记录。当前投递语义是至少一次：外部通知已成功但worker在确认SQLite状态前崩溃时，租约过期后可能再次投递。通知提供方应使用稳定fingerprint实现幂等。该worker只处理通知，不触发交易、平仓或账户操作；目前仍需由部署方配置notifier并将run_once接入可信调度器。


## USDT永续合约公开元数据

`get_futures_contract_metadata(symbol=None)` 读取公开 `/fapi/v1/exchangeInfo`，输出合约状态、合约类型、报价资产、上线/交割时间、上市天数及原始交易过滤器。可传入单个交易对筛选；无匹配交易对、无效serverTime、重复symbol或畸形过滤器会返回错误，不把未知状态当作可交易。

`tradable` 仅表示公开元数据中合约处于TRADING、属于USDT报价永续且未到交割时间；它不证明账户可交易，不包含私有杠杆档位、维持保证金、借币额度或强平规则，也不能识别市场操纵。当前尚未自动接入山寨币扫描器。


### Binance USD-M 强平公开流研究归档

`binance_force_order_research.py` 提供 `<symbol>@forceOrder` 公开 WebSocket 研究采集器。它不读取账户、不创建订单，归档在 `data/force_order_research.sqlite3`，并按复合事件键幂等去重。调用方负责选择研究交易对、运行线程和监控 `snapshot/stats` 等状态；当前模块不自动启动，也不把强平数据注入交易决策。

示例（仅在独立研究进程中运行）：

```python
from backend.market_data.binance_force_order_research import (
    BinanceForceOrderResearchStream,
)

collector = BinanceForceOrderResearchStream(["BTCUSDT", "ETHUSDT"])
try:
    collector.run_forever()
finally:
    collector.stop()
```

注意：Binance forceOrder 是 Binance USD-M 自身公开、采样/合并的强平订单事件，不是全市场完整强平清算带。连接断开/静默期间必须记录覆盖缺口，不得将缺失事件补成零。按需调用 `ForceOrderResearchStore.prune_before(now_ms - 2 * 365 * 24 * 60 * 60 * 1000)` 执行两年研究数据保留清理。研究统计只能与相同时间窗的行情、主动成交和波动状态对齐后使用。


强平研究运行器默认关闭，显式启用后可独立运行：

```bash
export FORCE_ORDER_RESEARCH_ENABLED=true
export FORCE_ORDER_RESEARCH_SYMBOLS=BTCUSDT,ETHUSDT
export FORCE_ORDER_RESEARCH_DB_PATH=data/force_order_research.sqlite3
python -m backend.market_data.binance_force_order_runtime
```

运行器每次启动时清理超过两年的强平研究数据，并每分钟输出连接健康状态；停止进程使用 SIGINT/SIGTERM。它不接入交易引擎，不能将强平流作为单独开仓信号。


### 官方宏观日历快照

`official_macro_calendar.py` 通过固定官方域名读取 Federal Reserve 统计日历 JSON、FOMC 会议日历、BLS ICS 和 BEA ICS。Fed 统计日历只纳入 Stat 类事件；FOMC 会议按第二天 14:00 美东时间估算政策声明时点，策略会议不作为利率决议；ICS 必须有明确时区和具体时分，只有日期的事件不进入交易风险窗口。所有时间均转换为 UTC 毫秒时间戳。

`refresh_market_event_filter()` 只有在全部官方来源成功且快照通过风险过滤器校验时才替换事件快照；任一来源失败会清空旧快照，让现有过滤器按缺少新鲜事件数据的规则阻止新开仓。影响窗口仍是初始研究参数，需以历史市场波动/点差/成交量反应进行校准。官方日历只提供计划时间，不代表公布内容、市场预期或实际冲击。


### Binance TradFi 个股永续公开行情（USDT / USDC）

`binance_tradfi_equity_catalog.py`从完整USD-M `exchangeInfo`动态发现个股永续候选，支持USDT和USDC两种结算资产；要求quoteAsset、marginAsset、settlementAsset与合约符号后缀严格一致。旧的USDT-only发现/采集接口继续保留兼容。ETF、指数、商品、外汇及未知分类不进入个股候选集。

`binance_tradfi_market_runtime.collect_all_listed_equity_perpetual_snapshots`对每个候选读取公开premiumIndex、bookTicker、depth、aggTrades、fundingRate和K线；`binance_tradfi_market_data.py`的只读WebSocket订阅计划及`binance_local_order_book.py`本地深度簿也支持显式白名单中的USDC合约。数据报告逐合约保留结算币种，并明确标记 `fx_conversion_performed=false`、`automatic_trading_allowed=false`。旧的 `collect_all_listed_usdt_equity_perpetual_snapshots`仍仅返回USDT合约。

**资金隔离：** 统一模拟账户仍只有初始200 USDT。USDC不与USDT按1:1合并；只有独立记账的USDC余额才可满足USDC保证金/结算要求。仅有200 USDT时，现有币种隔离风控必须拒绝USDC合约保证金授权。该改动只扩展公开行情观察，不接通USDC模拟下单，也不启用任何交易。完整边界见`docs/BINANCE_TRADFI_USDC_MARKET_DATA.md`。
