# 市场事件开仓风险过滤

## 目标与边界

`MarketEventRiskFilter` 为模拟交易开仓路径提供来源无关的事件窗口过滤，可接收宏观经济数据、交易所公告、重大安全事件、监管事件和代币解锁等事件。

- 只过滤**新开仓**；不修改已有仓位，不阻止止损、止盈或人工平仓。
- 分析阶段和最终执行阶段各检查一次，避免分析完成后事件窗口才开启。
- 默认只阻断 `high` 和 `critical` 事件；`low`、`medium` 仅记录、不阻断。
- 事件快照缺失、过期或无效时 fail closed，禁止新开仓。
- 本模块不联网、不抓取新闻，也不连接交易所私有接口；必须由调用方接入可信事件来源并定期更新快照。

## 事件数据格式

所有时间均使用 Unix 毫秒时间戳。事件窗口起止时刻均包含在阻断范围内。

```python
{
    "event_id": "us-cpi-2026-12",
    "event_type": "macro",  # macro / exchange_announcement / security_incident / token_unlock / regulatory / other
    "severity": "critical", # low / medium / high / critical
    "title": "高影响宏观数据公布",
    "start_time_ms": 1798156800000,
    "end_time_ms": 1798158600000,
    "symbols": [],
    "market_wide": True,
    "source": "trusted-calendar",
}
```

- `market_wide=True` 表示全市场事件，`symbols` 可为空。
- `market_wide=False` 时必须至少指定一个交易对，例如 `["BTCUSDT", "ETHUSDT"]`。
- 单个事件最长30天；快照最多5000条（可配置），防止无界内存增长。
- 默认快照最大允许陈旧时间为15分钟，可在构造时调整。

## 接入模拟交易服务

```python
import time

from backend.risk.market_event_filter import MarketEventRiskFilter
from backend.trading.paper_trading_service import PaperTradingService

event_filter = MarketEventRiskFilter(max_snapshot_age_ms=900_000)

# 由可信的宏观日历/交易所公告采集器生成完整事件快照。
event_filter.replace_events(
    events=trusted_event_snapshot,
    updated_at_ms=int(time.time() * 1000),
)

service = PaperTradingService(market_event_filter=event_filter)
```

当使用已注入的 `TradingEngine` 时，服务层与引擎必须共享同一个过滤器实例。事件采集器应在每次成功刷新后原子替换完整快照；采集失败时不要伪造空事件列表或刷新时间，否则会把未知状态误判为无风险。

## 运行规则

1. 快照缺失、过期或未来时间戳：拒绝开仓。
2. 事件等级命中阻断等级且交易对匹配、当前时间处于事件窗口：拒绝开仓，并返回事件ID、标题、来源和最早可重新评估时间。
3. 没有匹配的高影响事件：允许继续进入既有风控流程；这不代表策略本身一定获准交易。
4. 执行阶段重新检查事件窗口；事件在分析后新增或进入窗口时，旧分析不能绕过过滤器。

当前仓库尚未接入实际宏观日历、新闻或公告供应商。没有经过来源验证、时间同步和完整性检查的事件数据，不应接入自动开仓流程。
