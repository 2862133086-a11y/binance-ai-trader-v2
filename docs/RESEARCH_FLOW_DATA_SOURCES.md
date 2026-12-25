# 链上资金流、大户钱包与强平研究数据源

本模块只做公开数据采集后的来源验证、规范化和研究归档，不连接交易接口，不生成交易信号，不授权下单。规范化记录通过 `ResearchFlowArchiveStore` 写入 `data/research_flow_archive.sqlite3`，JSONL导入入口为 `python -m backend.market_data.research_flow_archive_cli`；归档读写与清理共用活动租约锁。API Key 必须通过部署环境的密钥管理注入，规范化器会剥离URL query/fragment，不得写入仓库、日志或样本数据。

## 数据源分层

| 数据类型 | 来源 | 用途 | 限制 |
|---|---|---|---|
| USD-M 强平快照 | Binance 官方 `!forceOrder@arr` | 观察公开强平订单快照、按币种/方向聚合 | 每个交易对每 1000ms 最多推送一个最大的强平订单；不是完整强平逐笔流水，未收到消息不能解释为没有强平 |
| EVM 链上转账 | Etherscan API V2 | 交易哈希、区块高度、地址、ERC-20 转账 | 需要 API Key；区块重组/索引延迟必须保留确认数和观察时间 |
| TRON 链上转账 | TronScan Mainnet API | TRX/TRC-20 地址流与转账 | Mainnet API Key 必需/强烈建议；严格限流，保留区块确认信息 |
| BTC 地址与交易 | mempool.space REST API | 地址交易、UTXO、mempool/confirmed 区分 | 公共服务有速率限制；地址流不等于交易所净流入/净流出 |
| 大额转账与地址归属 | Whale Alert API | 多链大额转账、第三方实体标签、交易所流向研究 | API Key/订阅；Enterprise API 历史窗口有限，完整历史需要更高等级；标签是第三方归因，不是链上事实 |
| 聚合链上指标 | Glassnode API | 交易所净流、交易所储备、稳定币供应、巨鲸净流等时间序列 | API 仅向符合条件的付费计划开放；指标可能修订，必须保存 revision/observed_at |

## 官方文档

- Binance USD-M 强平流：<https://developers.binance.info/en/docs/catalog/core-trading-derivatives-trading-usd-s-m-futures/api/ws-streams/market>
- Etherscan API V2：<https://etherscan.io/api>（免费档官方说明为每次最多1000条记录、每秒3次请求；超额需按返回码退避）
- TronScan API 网络与认证：<https://docs.tronscan.org/en/api/common-network-auth>（Mainnet要求API Key，429必须按Retry-After退避）
- mempool.space REST API：<https://mempool.space/docs/api/rest>（确认交易历史分页返回25条；mempool地址记录最多50条；公开服务有429限流）
- Whale Alert API：<https://developer.whale-alert.io/api-account/documentation>（Enterprise API仅提供90天交易历史；完整历史和批量Parquet/JSONL导出需Enterprise Big，且全历史覆盖并非14条链全部具备）
- Glassnode API：<https://docs.glassnode.com/basic-api/api>（API仅向Professional订阅用户另购API add-on开放）

## 数据规范与风控边界

1. 每条记录保存 source ID、官方/供应商域名、源 URL、事件/区块时间、观察时间、链、交易哈希、区块高度、确认数和修订版本。
2. EVM/TRON 代币原始整数值必须显式标记是否为 base units；按 token decimals 转换，不允许把原始整数误当成人类可读币数。已确认交易必须保留区块高度、区块哈希和 transfer/log index；最终性最低固定12次确认，不允许调用方自行降低。未确认记录标记 provisional。
3. 地址标签与链上事实分开保存：标签提供方、置信度、标签时间和交叉验证状态均需记录。交易所内部钱包迁移、自转账、托管归集不得自动解释为买入或卖出。
4. 区块确认不足的交易标记为 provisional；区块重组、供应商回补、时间戳漂移和数据缺口必须触发修订/重放，而不是覆盖历史证据。
5. Binance 强平流属于抽样快照，不能用于推算全市场精确强平总额；需要完整历史时必须另行引入有明确覆盖范围的归档供应商。
6. Whale Alert/Glassnode 标签和聚合指标只作为辅助证据；必须结合交易所净流、价格/成交量、订单簿流动性、波动率及多周期市场结构验证。
7. 上述全部链上/钱包/强平数据均为 research-only。它们不能独立开仓、平仓、调杠杆或增加金字塔仓位。
8. `ResearchFlowArchiveStore` 采用追加式记录，同一record_id的供应商修订作为独立版本保存；按事件时间保留最近两年。由 `python -m backend.market_data.archive_retention_cli --only public-market` 在完整性预检和独占保留租约下统一清理，交易账本/风险审计不在此清理范围内。
