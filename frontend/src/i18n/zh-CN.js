export const STATUS_LABELS = {
  healthy: "正常", running: "运行中", success: "成功", active: "已启用",
  degraded: "性能下降", stale: "数据过期", error: "异常", paused: "已暂停",
  background_error: "后台异常", unknown: "未知", observe_only: "仅观察",
  paper_execution_enabled: "模拟执行已启用", analysis_only: "仅分析",
  HOLD: "观望", hold: "观望", BUY: "买入", SELL: "卖出",
  LONG: "做多", SHORT: "做空", long: "做多", short: "做空",
  buy: "买入", sell: "卖出", candidate: "候选",
  research_only: "仅研究", SIMULATED_CANDIDATE: "模拟候选", alert: "研究预警", normal: "正常观察",
  filled: "已成交", partially_filled: "部分成交", pending: "待处理",
  new: "新建", open: "未完成", closed: "已关闭", canceled: "已撤销",
  cancelled: "已撤销", rejected: "已拒绝", expired: "已过期",
  success_with_warnings: "成功（有警告）",
  ok: "正常", insufficient_data: "样本不足", zero_variance: "收益无波动",
  positive_correlation: "正相关", negative_correlation: "负相关",
  low_correlation: "相关性较低",
};

export function translateStatus(value) {
  const raw = String(value || "unknown");
  return STATUS_LABELS[raw] || STATUS_LABELS[raw.toLowerCase()] || raw;
}
