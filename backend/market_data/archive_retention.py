"""滚动两年市场数据保留策略；不清理交易账本和审计证据。"""
from datetime import datetime, timezone


RETENTION_YEARS = 2
DAY_MS = 86_400_000


def two_year_cutoff_ms(now_ms=None):
    """返回UTC日历两年前的毫秒时间戳，闰日回退到当月最后一天。"""
    if now_ms is None:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    if isinstance(now_ms, bool) or not isinstance(now_ms, int) or now_ms <= 0:
        raise ValueError("now_ms必须是正的毫秒时间戳")
    try:
        current = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
        try:
            cutoff = current.replace(year=current.year - RETENTION_YEARS)
        except ValueError:
            cutoff = current.replace(year=current.year - RETENTION_YEARS, day=28)
        return int(cutoff.timestamp() * 1000)
    except (OverflowError, OSError, ValueError):
        raise ValueError("now_ms超出支持的UTC日期范围") from None
