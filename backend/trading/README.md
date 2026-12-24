# Paper Trading

模拟交易中心，负责模拟账户管理、交易执行、盈亏计算、风控熔断和交易历史记录。

## 核心功能

1. 初始模拟资金默认 200 USDT。
2. 单仓位管理，开仓、平仓均受并发锁保护。
3. 做多止损和基于流动性目标的自动止盈；做空默认关闭，显式启用仅限研究/测试。
4. 手续费、开仓滑点、平仓滑点和订单簿预估成交价。
5. 普通币和山寨币独立风险、名义仓位上限。
6. 每日亏损熔断和连续亏损保护。
7. 止损后默认观察冷却 300 秒，可配置并持久化。
8. 交易历史、余额、持仓和账户风险状态原子持久化。
9. 状态文件损坏或配置不一致时拒绝启动，不静默重置账户。
10. 交易绩效、净盈亏和回撤统计。
11. 结构化交易复盘：估算初始风险、R倍数、费用拖累和滑点影响，并按多空及山寨币分组汇总。

## 行情与策略编排

PaperTradingService 负责把公开行情接入模拟账户：

1. 拉取币安 USDT 永续合约已收盘 K 线。
2. 调用 TradingEngine 分析趋势、ATR、市场结构、流动性和成交量。
3. 计算动态止损、流动性止盈目标和风险收益比。
4. 获取最新 ticker 和订单簿快照。
5. 检查报价新鲜度、交易对一致性、价格异动、订单簿价差、深度和预估滑点。
6. 使用订单簿预估成交价重新校准仓位，收敛后才允许模拟开仓。
7. 分析结果由当前 TradingEngine 使用进程内密钥签名，执行前验证内容完整性；签名结果过期后失效，同一分析只能尝试执行一次。分析时钟注入也会拒绝未来时间，防止把尚未收盘的K线伪装成已收盘数据。
8. 只调用 PaperTrader，不具备真实下单能力。

WebSocket 正常行情可监控持仓止损和止盈。异常跳变会先通过 REST ticker 二次确认，避免单个异常 tick 误触发退出。行情时间戳倒退、重复或过期时拒绝更新。

## 使用示例

```python
from backend.trading.paper_trader import PaperTrader
from backend.trading.trading_engine import TradingEngine
from backend.trading.paper_trading_service import PaperTradingService

paper_trader = PaperTrader(
    initial_balance=200,
    state_file="data/paper_account.json",
)

service = PaperTradingService(
    trading_engine=TradingEngine(
        paper_trader=paper_trader,
    ),
)

# execute=True 只会进行模拟开仓，不会发送真实订单。
result = service.evaluate_symbol(
    "BTCUSDT",
    interval="5m",
    limit=100,
    execute=True,
)

# 可将WebSocket客户端放入独立线程运行。
websocket_client = service.create_websocket(["BTCUSDT"])
```

不配置 state_file 时，账户状态仅保存在进程内存中。配置后，data/ 已加入 .gitignore，避免本地模拟账户文件被误提交。

## 安全原则

1. 当前版本只允许模拟交易，不连接真实交易账户。
2. 每笔交易必须通过统一风控和订单簿审核。
3. 山寨币使用更小风险和仓位上限，并采用更严格的异动、价差和深度阈值。
4. 普通模拟账户默认 `allow_short=False`。完整永续保证金、强平价和跳空损失模型完成前不开放常规做空；研究/测试显式启用时仍需独立专项审核和执行阶段复核。
5. 模拟开仓必须使用同一 TradingEngine 实例生成的未修改、未过期分析结果；分析签名不能跨引擎复用，也不能重放。
6. 止损后先观察，不立即反手。
7. 所有账户资金变化和交易结果都必须可核对。

复盘示例：

```python
from backend.trading.trade_review import review_trades

# paper_trader.history 是已平仓交易记录列表。
review = review_trades(paper_trader.history)
print(review["summary"])
print(review["by_side"])
print(review["by_asset_type"])
```

## 尚待完成

- 真实公开行情接口的长期联调、断线重连和稳定性验证。
- 跨日持仓的日风险归属精细核算。
- 订单簿 WebSocket 增量维护和更精细的市场冲击模型。
- 普通方向性做空仍缺完整保证金与强平模型，默认关闭；即使显式启用也不能代表真实期货风险已被完整模拟。
- 实盘交易接口仍未开放；任何真实资金交易必须另行明确授权。


## 结构化交易复盘

`trade_review.py` 对已平仓记录进行确定性复盘，先核对成交价格、滑点、手续费和净盈亏，再计算初始风险估算、R倍数、收益率和费用拖累。批量复盘支持按多空方向和山寨币类别汇总。

该模块只输出可核对事实和提示，不推断交易失败的因果，不自动修改策略参数，也不代表AI学习系统已经完成。


## 资金费率套利双腿模拟执行

`funding_arbitrage_paper_trader.py` 提供独立的现货/永续双腿模拟账本，按真实方向记入资金费现金流、借币成本、开平仓手续费、滑点和净盈亏。`funding_arbitrage_execution.py` 在其前面增加成交协调层：

- 两腿均衡全额或部分成交时，只按匹配的模拟规模创建套利仓位。
- 无成交时记录 no_fill，不创建仓位。
- 单腿成交、另一腿未成交，或双腿成交偏差超过阈值时，进入 emergency_unwind 分支，并将已成交敞口的往返手续费/滑点估算成本记入独立执行流水和模拟账户余额，不留下模拟套利仓位。
- 所有事件标记 paper_only；成交比例是模拟撮合输入，不是交易所真实回报。
- 当前紧急退出成本是保守估算，不是订单簿级成交仿真；尚未模拟排队、部分撤单、保证金强平、借币召回和交易所故障。


## 资金费率套利双腿模拟执行

- `funding_arbitrage_paper_trader.py` 维护独立的套利模拟余额、双腿数量、成交价、开平仓费用、资金费收入、借币成本和净盈亏。
- `funding_arbitrage_execution.py`（若启用）负责协调两腿模拟成交状态；部分成交、腿间失衡或超时必须进入修复/紧急退出状态，不得把单腿敞口当作完整套利仓位。
- `funding_arbitrage_guard.py` 监控基差偏离、腿间名义金额失衡、行情新鲜度、保证金覆盖、最大持有时长和组合亏损阈值。
- 行情失效时只允许暂停并刷新数据；只有两腿均有新鲜有效报价时，模拟执行器才可处理退出。
- 所有资金费入账使用实际结算费率，不使用预测费率；预测值只用于开仓前成本估算。
- 上述模块均为模拟研究工具，不连接真实交易账户，不发送真实订单。风险阈值仍需通过历史数据和长期模拟验证。

- 双腿成交后按不利成交价反算数量，避免滑点导致两腿名义金额在入场时失衡。
- 小幅成交尾差会按入场+紧急退出费用/滑点估算，并记入模拟账户余额和最终净盈亏；超出阈值或单腿未成交则走紧急退出模拟分支，独立成本流水可追溯时间、原因和扣款后余额。
- 负费率现货空头的资金费结算必须提供结算时现货价格，借币成本按该现货价格和该笔仓位的借币小时费率计价。
- `funding_arbitrage_risk_controller.py` 将基差、腿间失衡、保证金覆盖、持有时长和最大亏损监控结果接入模拟平仓；行情过期或时间戳无效时只暂停刷新，不使用陈旧报价平仓。


风险控制补充：套利风险守卫拒绝同方向双腿（这意味着未对冲的方向性敞口），并在估算未实现净盈亏时扣除预计平仓手续费与滑点。风险控制器仅对 PaperTrader 执行模拟平仓。保证金权益和维持保证金目前仍由调用方提供，不是币安逐档保证金/强平价模型；不可据此判断真实账户安全。


### 双腿模拟订单状态机

`funding_arbitrage_order_state.py` 单独追踪现货腿和永续腿的提交、部分成交、完全成交、撤单中、撤单、拒单和超时状态。它会将单腿已成交而对腿未完成标记为 `HEDGE_INCOMPLETE`；一腿终态且无成交时要求取消另一腿；已出现单腿成交而另一腿终止时输出 `EMERGENCY_UNWIND_REQUIRED`。成交数量必须单调增加且不能超过委托量，订单事件时间必须严格递增。该状态机只接受模拟回报，不调用真实交易所订单接口。执行协调器的 `execute_from_order_state` 已连接该状态机：完整双腿成交才尝试由 PaperTrader 接管；一腿拒单/撤单会要求取消对腿；单腿已成交而对腿终止时记入紧急退出成本；若两腿已成交但模拟账户拒绝接管，也会记录模拟紧急退出成本。


### 资金费率套利模拟账户持久化

`FundingArbitragePaperTrader` 可注入 `FundingArbitrageAccountStore`，将余额、当前双腿仓位、资金费/借币结算、平仓历史和紧急退出成本写入SQLite。每次变更使用版本号乐观锁和事务保存；保存失败会回滚本次内存变更，检测到其他实例已更新账户时拒绝陈旧写入。重启时会恢复账户，并要求风险配置与原账户快照完全一致。

```python
from backend.trading.funding_arbitrage_account_store import FundingArbitrageAccountStore
from backend.trading.funding_arbitrage_paper_trader import FundingArbitragePaperTrader

store = FundingArbitrageAccountStore("data/funding_arbitrage_paper.sqlite3")
trader = FundingArbitragePaperTrader(
    initial_balance=200.0,
    state_store=store,
    account_key="funding-arbitrage-paper",
)
```

调用方负责在进程结束时关闭 `store`。未注入持久化存储时，模拟账户仍为进程内存状态。该模块只记录纸面模拟结果，不具备真实交易下单能力。


双腿模拟订单状态机也可复用同一个 `FundingArbitrageAccountStore`：构造时传入 `state_store=store` 和唯一的 `order_key`，每次已接受的订单状态更新都会持久化双腿状态及事件历史。重启后可通过 `FundingArbitrageOrderStateMachine.restore_from_store(store, order_key)` 恢复部分成交/撤单/超时状态，再交给执行协调器继续进行纸面风险处理。陈旧实例写入会因版本冲突被拒绝，避免覆盖更新状态。


### 订单簿深度撮合模拟

`funding_arbitrage_fill_simulator.py` 对调用方提供的现货/永续订单簿快照逐档模拟市价单：买入消耗卖盘、卖出消耗买盘，按目标名义金额换算目标数量，输出实际模拟成交数量、成交名义金额、VWAP、成交比例、盘口价差、相对中间价冲击和未成交尾量。快照时间超过默认1.5秒、时间戳在未来、盘口交叉、深度排序错误、非有限数值或滑点越过上限时拒绝/停止撮合。

该模块目前是纯函数模拟器，**尚未自动拉取盘口或接入双腿协调器**。静态盘口无法模拟队列位置、市场冲击随时间变化、撤单竞态、网络延迟和真实交易所成交回报；输出不能当成可执行报价或真实成交概率。


双腿订单簿模拟已接入 `FundingArbitrageExecutionCoordinator.execute_from_order_books(...)`。该入口分别按策略方向选择现货/永续的买卖盘，逐档模拟两腿成交，再将实际VWAP和实际成交基础币数量交给纸面账户。两腿配对以**基础币数量**为准，而不是简单比较USDT名义金额；若数量偏差超过阈值，会按两腿实际成交金额估算紧急退出成本。不同成交价会形成不同的腿名义金额，仍须通过账户的腿间名义金额偏差限制。


现货借币成本支持按每个结算区间传入 `effective_spot_borrow_rate_per_hour`，该值被解释为**刚结束区间的有效平均小时利率**，用于计算本区间成本，并作为下一结算区间的默认利率；每个区间的起止时间、利率、来源和成本都会写入仓位记录。若不传，则沿用上次确认利率。负费率套利的借币可用性仍需调用方每次核验；该模拟参数不代表币安实时借币报价或可借额度。


若调用方收到现货借币召回通知，可调用 `handle_spot_borrow_recall(...)` 触发模拟双腿强制平仓，平仓历史会标记 `spot_borrow_recall`，并按最后确认的借币小时利率计入最后一段借币成本。该方法只处理调用方提供的召回事件，不会自动查询交易所借币额度/召回状态，也不代表真实借币或还币操作。


风险控制器可接收外部确认的 `spot_borrow_available` 状态。若现货空头持仓的借币状态变为不可用/召回，且两腿行情时间戳与价格均有效，会触发模拟强制平仓；若行情过期或无效，则暂停并要求刷新，不会用旧报价强行平仓。该状态必须由外部借币数据源提供，当前项目尚未接入币安实时借币额度和召回推送。


若需要从公开市场数据直接走完整的**纸面撮合**链路，可调用 `FundingArbitrageExecutionCoordinator.execute_from_public_order_books(candidate, ...)`。该方法先并行获取币安现货和永续订单簿，校验双腿接收时间偏差，再以本机当前时间检查快照新鲜度，最后进行静态深度撮合并把结果交给 PaperTrader。任何一腿数据失败或过期都会拒绝开仓。该入口不提交真实订单，不连接用户账户；静态深度撮合仍不等同真实成交。


双腿订单状态路由区分“首腿已成交、对腿仍在活动中”和“某腿终态且另一腿仍需撤销”：前者返回 `awaiting_counterleg_completion`，等待对腿继续完成对冲；后者返回 `cancel_other_leg_required`。只有对腿终态后仍存在未对冲成交量，才进入紧急退出记账，不会把仍在活动的对腿误判为应立即取消。

若两腿均已模拟成交但 PaperTrader 拒绝接管（例如现货借币未确认），协调器也会记入两腿紧急退出估算成本，不再只返回 rejected 而遗漏已成交敞口的纸面退出成本。

### 套利模拟账户负债与紧急退出记账

套利模拟账本在极端行情或未对冲腿紧急退出成本超过剩余权益时，不再拒绝记账并丢失风险结果，而是记录负余额并标记 `bankrupt=true`。破产状态会随SQLite快照持久化和恢复；账户权益为负或归零时禁止新开仓。若仍有已开仓套利组合，结算和模拟平仓仍可继续，以便如实记录最终结果；平仓后若权益恢复为正，破产标记会随余额状态清除。

这属于纸面账本的理论负债记录，不是交易所保证金、强平或有限责任保护模型。紧急退出成本仍是估算值；不能据此推断真实账户可按该成本成交。

套利账户若在仍有未平仓双腿时因资金费/借币成本或执行调整而出现负权益，会持久化 `bankrupt=true` 与负余额。重启后仍可恢复并继续结算、模拟平仓；只有禁止新开仓，不能为了消除负余额而丢弃未平仓组合。平仓后若权益仍为负，账户继续保持破产状态。
