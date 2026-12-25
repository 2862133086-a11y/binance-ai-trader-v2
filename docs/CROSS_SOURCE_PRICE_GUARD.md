# 现货/永续跨源价格守卫

## 用途

跨源守卫在模拟交易开仓前比较现货与USDT永续报价，防止报价不同步、过期或基差异常时继续开仓。

- 同时校验交易对、报价时间差、每个报价的年龄和永续相对现货的基差。
- 默认报价最大时间差10秒、报价最大年龄5秒、基差偏离阈值5%。
- 任一来源失败、交易对不一致、时间戳无效/位于未来、报价过期、时间差超限或基差超限，均 fail closed。
- 只影响新开仓；不会阻止已有仓位的止损/止盈退出。

## 显式启用

现货来源由调用方注入。默认不启用跨源守卫，避免在未配置现货数据源的环境中假装完成了双源校验。

```python
from backend.market_data.binance_public import get_ticker
from backend.market_data.cross_source_monitor import CrossSourcePriceGuard
from backend.trading.paper_trading_service import PaperTradingService

guard = CrossSourcePriceGuard(
    max_timestamp_skew_ms=10_000,
    max_quote_age_ms=5_000,
    max_basis_deviation_rate=0.05,
)

service = PaperTradingService(
    spot_price_source=get_ticker,
    cross_source_price_guard=guard,
)
```

来源返回对象需包含 `status="success"`、`symbol` 和正有限数 `price`。时间戳使用 Unix 毫秒；若现货来源未提供时间戳，服务会使用本地接收时间。永续价格来源应提供时间戳。

## 风险解释

基差阈值是保守的初始保护参数，不是套利信号或统计意义上的异常置信度。不同合约、币种和市场状态的正常基差不同；上线长期模拟前，应按币种流动性、资金费率、波动率和时段独立校准。当前守卫没有建立连续历史基差分布，也不会自动调整阈值。
