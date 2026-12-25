# 风险控制模块

本模块的项目风险规则、资产类别杠杆上限、200 USDT 统一账户要求、安全边界、风险参数和未验收任务统一维护在根目录 [TASKS.md](../../TASKS.md)。

本目录仅存放风险控制代码，例如：
- `risk_manager.py`：单笔风险和账户级熔断。
- `position_sizer.py`：根据止损距离计算仓位。
- `portfolio_risk.py`：组合敞口和风险预算。
- `unified_portfolio_risk.py`：跨资产研究用组合风险评估器，当前尚未接入统一运行时，且旧 `us_equity` 标签不代表已支持 Binance TradFi 个股永续。
- `market_event_filter.py`：重大事件开仓过滤器。
- `position_change_guard.py`：仓位增加/减少的风险约束。

**硬规则：** 风控拥有最终否决权；数据缺失或不可信时 fail closed；不允许马丁、亏损补仓或绕过止损；任何新功能不得自行取得下单权限。当前仅模拟交易，不接真实账户、不提交真实订单。
